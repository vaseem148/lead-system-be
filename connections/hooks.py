"""The doors for the outside world. Each one checks who is knocking before anything is saved."""
import hashlib
import hmac
import json
import uuid
from datetime import date
from decimal import Decimal, InvalidOperation

from django.http import HttpResponse
from django.utils.crypto import constant_time_compare
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from ads.models import DailyStat
from leads import phones

from . import meta
from .inbound import receive
from .models import Connection
from .readers import MOBILE


class Hook(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]


def text_of(data, key):
    return data.get(key) if isinstance(data.get(key), str) else ""


class MetaHook(Hook):
    """Lead forms, Page messages, Instagram DMs and WhatsApp all come to this one address."""

    def get(self, request):
        ask = request.query_params
        right = constant_time_compare(ask.get("hub.verify_token", ""), Connection.get("meta").hook_key)
        if ask.get("hub.mode") == "subscribe" and right:
            return HttpResponse(ask.get("hub.challenge", ""), content_type="text/plain")
        return Response({"detail": "Wrong verify token."}, status=403)

    def post(self, request):
        body = request.body
        secret = Connection.get("meta").secrets.get("app_secret", "")
        signature = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        if not secret or not constant_time_compare(request.headers.get("X-Hub-Signature-256", ""), signature):
            return Response({"detail": "Wrong signature."}, status=403)
        try:
            data = json.loads(body)
        except ValueError:
            return Response({"detail": "Not JSON."}, status=400)
        on = set(Connection.objects.filter(enabled=True).values_list("key", flat=True))
        for entry in data.get("entry", []):
            for source, external_id, payload in self.split(data.get("object"), entry):
                if source in on:
                    receive(source, external_id, payload)
        return Response({"ok": True})

    @staticmethod
    def split(kind, entry):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            if change.get("field") == "leadgen" and value.get("leadgen_id"):
                yield "meta", value["leadgen_id"], {"leadgen_id": str(value["leadgen_id"]), "form_id": value.get("form_id")}
            elif kind == "whatsapp_business_account" and change.get("field") == "messages":
                names = {c.get("wa_id"): c.get("profile", {}).get("name", "") for c in value.get("contacts", [])}
                for message in value.get("messages", []):
                    if message.get("type") != "reaction" and message.get("from"):
                        yield "whatsapp", message["id"], {"message": message, "name": names.get(message["from"], "")}
        for item in entry.get("messaging", []):
            message = item.get("message") or {}
            if message.get("mid") and not message.get("is_echo") and not message.get("is_deleted"):
                yield "instagram_dm" if kind == "instagram" else "messenger", message["mid"], item


class WebsiteHook(Hook):
    """Open to every website, so it has a spam check and a limit per visitor."""

    parser_classes = [JSONParser, FormParser, MultiPartParser]
    throttle_scope = "website_form"

    def get_throttles(self):
        return [ScopedRateThrottle()] if self.request.method == "POST" else []

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        response["Access-Control-Allow-Origin"] = "*"
        response["Access-Control-Allow-Headers"] = "Content-Type"
        response["Access-Control-Allow-Methods"] = "POST, OPTIONS"
        response["Access-Control-Max-Age"] = "86400"
        return response

    def options(self, request, key):
        return Response(status=204)

    def post(self, request, key):
        connection = Connection.get("website")
        if not connection.enabled or not constant_time_compare(key, connection.hook_key):
            return Response({"detail": "This form address is not active."}, status=404)
        if not hasattr(request.data, "items"):
            return Response({"detail": "Send the form fields as one object."}, status=400)
        fields = {str(k)[:60]: str(v)[:4000] for k, v in list(request.data.items())[:40] if isinstance(v, (str, int, float))}
        why = self.spam(fields)
        if why:
            receive("website", uuid.uuid4(), fields, spam=why)
            return Response({"ok": True}, status=201)  # a robot learns nothing from the answer
        if not any(phones.normalise(fields.get(name)) for name in MOBILE) and "@" not in fields.get("email", ""):
            return Response({"detail": "Enter a 10-digit mobile number."}, status=400)
        receive("website", uuid.uuid4(), fields)
        return Response({"ok": True}, status=201)

    @staticmethod
    def spam(fields):
        if fields.get("company_site"):
            return "Hidden field was filled"
        seconds = fields.get("seconds", "")
        if seconds.isdigit() and int(seconds) < 2:
            return "Sent faster than a person can type"
        text = " ".join(value for key, value in fields.items() if key != "page").lower()
        if text.count("http://") + text.count("https://") >= 2 or "[url=" in text:
            return "Too many links"
        return ""


class GoogleAdsHook(Hook):
    def post(self, request):
        data = dict(request.data) if isinstance(request.data, dict) else {}
        # Google's own samples write this key both ways. It is checked, then left out of the saved copy.
        key = text_of(data, "google_key") or text_of(data, "Google_key")
        data = {name: value for name, value in data.items() if name.lower() != "google_key"}
        connection = Connection.get("google_ads")
        if not connection.enabled or not constant_time_compare(key, connection.hook_key):
            return Response({"message": "Wrong key."}, status=403)
        if not data.get("lead_id"):
            return Response({"message": "lead_id is missing."}, status=400)
        # Google repeats the same id for every test, and each test should show up.
        receive("google_ads", f"test-{uuid.uuid4()}" if data.get("is_test") else data["lead_id"], data)
        return Response({})


class GoogleAdsSpend(Hook):
    """Daily numbers from the small script that runs inside Google Ads."""

    words = {"ENABLED": "active", "PAUSED": "paused"}

    def post(self, request):
        data = request.data if isinstance(request.data, dict) else {}
        connection = Connection.get("google_ads")
        if not connection.enabled or not constant_time_compare(text_of(data, "key"), connection.hook_key):
            return Response({"detail": "Wrong key."}, status=403)
        rows = data.get("rows")
        saved = sum(self.save(row) for row in rows[:1000] if isinstance(row, dict)) if isinstance(rows, list) else 0
        connection.ok()
        return Response({"saved": saved})

    def save(self, row):
        try:
            day = date.fromisoformat(row["date"])
            cost = Decimal(str(row.get("cost") or 0)).quantize(Decimal("0.01"))
            numbers = {name: max(0, round(float(row.get(name) or 0))) for name in ("clicks", "impressions", "leads")}
            campaign, ad_set = meta.find_ad_set(row["campaign_id"], row.get("campaign"), row["ad_group_id"], row.get("ad_group"), "google")
            if not ad_set:
                return False
        except (KeyError, TypeError, ValueError, InvalidOperation):
            return False
        self.rename(campaign, row.get("campaign"), row.get("campaign_status"))
        self.rename(ad_set, row.get("ad_group"), row.get("ad_group_status"))
        DailyStat.objects.update_or_create(ad_set=ad_set, date=day, defaults={"spend": cost, **numbers})
        return True

    def rename(self, target, name, status):
        new = (str(name or target.name)[:200], self.words.get(status, "off"))
        if (target.name, target.status) != new:
            target.name, target.status = new
            target.save(update_fields=["name", "status"])


class IndiaMartHook(Hook):
    def post(self, request, key):
        connection = Connection.get("indiamart")
        if not connection.enabled or not constant_time_compare(key, connection.hook_key):
            return Response({"detail": "This address is not active."}, status=404)
        found = request.data.get("RESPONSE") if isinstance(request.data, dict) else None
        for lead in found if isinstance(found, list) else [found]:
            if isinstance(lead, dict) and lead.get("UNIQUE_QUERY_ID"):
                receive("indiamart", lead["UNIQUE_QUERY_ID"], lead)
        return Response({"code": 200, "status": "Success"})
