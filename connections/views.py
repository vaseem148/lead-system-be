import secrets as random

from django.conf import settings
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.auth import IsOwner, acting_role, may
from leads import phones
from leads.secrets import token_hash

from . import catalog, inbound, meta
from .models import ClaudeKey, Connection, InboundEvent, new_key


def _item(key):
    item = catalog.BY_KEY.get(key)
    if not item:
        raise NotFound("There is no such connection.")
    return item


def _card(key):
    return next(card for card in catalog.all_cards() if card["key"] == key)


class Connections(APIView):
    permission_classes = [may("connections")]

    def get(self, request):
        return Response(catalog.all_cards())


class OneConnection(APIView):
    permission_classes = [may("connections")]

    def get(self, request, key):
        _item(key)
        shown = str if acting_role(request).may("numbers") else phones.mask_text  # some people type a number as their name
        events = InboundEvent.objects.filter(source=key).select_related("lead")[:12]
        return Response(
            _card(key)
            | {
                "events": [
                    {
                        "id": e.id, "status": e.status, "note": e.error, "at": e.received_at,
                        "lead": {"id": e.lead.id, "name": shown(e.lead.name)} if e.lead else None,
                    }
                    for e in events
                ]
            }
        )

    def patch(self, request, key):
        item, data = _item(key), request.data
        if item.get("later"):
            raise ValidationError({"detail": "This source is not built yet."})
        connection = Connection.get(key)
        for field in item["fields"]:
            if field["name"] not in data:
                continue
            value = str(data[field["name"]] or "").strip()
            if field.get("secret"):
                if value:  # an empty box means 'keep the saved one'
                    connection.set_secret(field["name"], value)
            else:
                connection.config[field["name"]] = value[:100]
        if data.get("new_key"):
            connection.hook_key = new_key()
        if "enabled" in data:
            connection.enabled = bool(data["enabled"])
        if connection.enabled:
            missing = catalog.missing(connection, item)
            if missing:
                raise ValidationError({"detail": f"Fill in: {', '.join(missing)}."})
        connection.last_error, connection.last_error_at = "", None
        connection.save()
        return Response(_card(key))


class TestConnection(APIView):
    permission_classes = [may("connections")]

    def post(self, request, key):
        item, connection = _item(key), Connection.get(key)
        if not item.get("can_test"):
            raise ValidationError({"detail": "This source has no test. Send one lead from the other side."})
        if catalog.missing(connection, item):
            raise ValidationError({"detail": "Save the details first."})
        if key == "meta":
            steps = meta.check()
        else:
            try:
                steps = [{"label": "Number found and live", "ok": True, "detail": meta.check_whatsapp(connection.config)}]
            except meta.GraphError as error:
                steps = [{"label": "Number found and live", "ok": False, "detail": str(error)}]
        bad = next((step for step in steps if not step["ok"]), None)
        connection.failed(bad["detail"]) if bad else connection.ok()
        return Response({"steps": steps, "card": _card(key)})


class SyncNow(APIView):
    permission_classes = [may("connections")]

    def post(self, request, key):
        if key != "meta":
            raise ValidationError({"detail": "This source sends its data by itself."})
        connection = Connection.get("meta")
        try:
            found = inbound.catch_up_meta()
            if connection.config.get("ad_account_id"):
                meta.sync_ads()
        except meta.GraphError as error:
            connection.failed(error)
            raise ValidationError({"detail": str(error)})
        connection.ok()
        return Response({"found": found, "card": _card(key)})


class ReleaseEvent(APIView):
    """'Not spam' and 'Try again' on a delivery."""

    permission_classes = [may("connections")]

    def post(self, request, pk):
        event = get_object_or_404(InboundEvent, pk=pk, status__in=["spam", "failed", "pending"])
        if not event.payload:
            raise ValidationError({"detail": "This delivery is too old. Its details were removed."})
        event.status, event.tries = "pending", 0
        lead = inbound.work_on(event)
        if not lead:
            raise ValidationError({"detail": event.error or "This delivery is not a lead."})
        return Response({"lead": lead.id})


# Claude --------------------------------------------------------------------------------------------------------------


def _key(key):
    return {"id": key.id, "name": key.name, "ending": key.ending, "created_at": key.created_at, "last_used_at": key.last_used_at}


class ClaudeKeys(APIView):
    permission_classes = [IsOwner]

    def get(self, request):
        return Response(
            {"address": f"{settings.PUBLIC_URL}/mcp", "keys": [_key(k) for k in ClaudeKey.objects.filter(revoked_at=None)]}
        )

    def post(self, request):
        name = str(request.data.get("name", "")).strip()[:60] or "Claude"
        token = f"leads_{random.token_urlsafe(32)}"
        key = ClaudeKey.objects.create(name=name, key_hash=token_hash(token), ending=token[-4:], created_by=request.user)
        return Response(_key(key) | {"token": token}, status=201)


class RevokeClaudeKey(APIView):
    permission_classes = [IsOwner]

    def delete(self, request, pk):
        ClaudeKey.objects.filter(pk=pk).update(revoked_at=timezone.now())
        return Response(status=204)
