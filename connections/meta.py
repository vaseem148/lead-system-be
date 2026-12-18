"""Meta Graph API: leads, chat names, ad numbers and pausing ads."""
import hashlib
import hmac
from datetime import date, datetime, timedelta

import requests
from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

BASE = f"https://graph.facebook.com/{settings.META_GRAPH_VERSION}"
LEAD_FIELDS = "id,created_time,field_data,ad_id,ad_name,adset_id,adset_name,campaign_id,campaign_name,form_id,platform,is_organic"


class GraphError(Exception):
    """Text from Meta, safe to show: it never holds a token."""


def _connection():
    from .models import Connection

    return Connection.get("meta")


def call(path, params=None, *, token=None, method="GET", timeout=10):
    secrets = _connection().secrets
    token = token or secrets.get("access_token")
    if not token:
        raise GraphError("The Meta access token is not saved yet.")
    params = dict(params or {})
    if secrets.get("app_secret"):
        params["appsecret_proof"] = hmac.new(secrets["app_secret"].encode(), token.encode(), hashlib.sha256).hexdigest()
    try:
        # The token goes in a header, so it never lands in a log line with the address.
        answer = requests.request(method, f"{BASE}/{path}", params=params, headers={"Authorization": f"Bearer {token}"}, timeout=timeout)
        body = answer.json()
    except requests.RequestException:
        raise GraphError("Meta did not answer. It will be tried again.") from None
    except ValueError:
        raise GraphError(f"Meta sent an answer that cannot be read (code {answer.status_code}).") from None
    if not answer.ok or (isinstance(body, dict) and "error" in body):
        error = body.get("error", {}) if isinstance(body, dict) else {}
        raise GraphError(error.get("error_user_msg") or error.get("message") or f"Code {answer.status_code}")
    return body


def pages(path, params, *, token=None, limit=2000):
    """All rows of a list, page by page."""
    params, count = {"limit": 100, **params}, 0
    while True:
        body = call(path, params, token=token, timeout=30)
        for row in body.get("data", []):
            yield row
            count += 1
        after = body.get("paging", {}).get("cursors", {}).get("after")
        if not after or not body.get("paging", {}).get("next") or count >= limit:
            return
        params["after"] = after


def page_token():
    """Leads and chats need the Page's own token. It is read with the saved system user token."""
    connection = _connection()
    page_id = connection.config.get("page_id")
    if not page_id:
        raise GraphError("The Facebook Page ID is not saved yet.")
    key = f"page-token:{connection.pk}:{hashlib.sha256((connection.sealed + page_id).encode()).hexdigest()}"
    token = cache.get(key)
    if not token:
        token = call(page_id, {"fields": "access_token"}).get("access_token")
        if not token:
            raise GraphError("The token has no access to this Page.")
        cache.set(key, token, 3600)
    return token


def get_lead(leadgen_id):
    return call(leadgen_id, {"fields": LEAD_FIELDS}, token=page_token(), timeout=6)


def new_leads(since):
    """Every form lead since a moment. Fills the gap if Meta's live delivery missed one."""
    token = page_token()
    page_id = _connection().config["page_id"]
    stamp = int(since.timestamp())
    for form in pages(f"{page_id}/leadgen_forms", {"fields": "id,name,status"}, token=token):
        rule = f'[{{"field":"time_created","operator":"GREATER_THAN","value":{stamp}}}]'
        for lead in pages(f"{form['id']}/leads", {"fields": LEAD_FIELDS, "filtering": rule}, token=token):
            yield lead | {"form_name": form.get("name", "")}


def form_name(form_id):
    key = f"form-name:{form_id}"
    name = cache.get(key)
    if name is None:
        try:
            name = call(form_id, {"fields": "name"}, token=page_token(), timeout=5).get("name", "")
        except GraphError:
            return ""
        cache.set(key, name, 24 * 3600)
    return name


def person_name(sender_id, instagram=False):
    try:
        person = call(sender_id, {"fields": "name,username" if instagram else "first_name,last_name"}, token=page_token(), timeout=5)
    except GraphError:
        return ""
    return person.get("name") or person.get("username") or f"{person.get('first_name', '')} {person.get('last_name', '')}".strip()


STATUS = {"ACTIVE": "active", "PAUSED": "paused", "CAMPAIGN_PAUSED": "paused", "ADSET_PAUSED": "paused"}
# Meta reports one lead under several names. The first one found is the total; adding them would count twice.
LEAD_ACTIONS = ["lead", "onsite_conversion.lead_grouped", "leadgen_grouped", "offsite_conversion.fb_pixel_lead"]


def count_leads(actions):
    found = {a.get("action_type"): int(float(a.get("value", 0))) for a in actions or []}
    return next((found[name] for name in LEAD_ACTIONS if name in found), 0)


def sync_ads(days=30):
    from ads.models import AdSet, Campaign, DailyStat

    account = _connection().config.get("ad_account_id", "").removeprefix("act_")
    if not account:
        raise GraphError("The ad account ID is not saved yet.")
    campaigns, ad_sets = {}, {}
    for row in pages(f"act_{account}/campaigns", {"fields": "id,name,effective_status"}):
        campaigns[row["id"]], _ = Campaign.objects.update_or_create(
            platform="meta", external_id=row["id"],
            defaults={"name": row["name"][:200], "status": STATUS.get(row.get("effective_status"), "off")},
        )
    for row in pages(f"act_{account}/adsets", {"fields": "id,name,effective_status,campaign_id"}):
        if row["campaign_id"] in campaigns:
            ad_sets[row["id"]], _ = AdSet.objects.update_or_create(
                campaign=campaigns[row["campaign_id"]], external_id=row["id"],
                defaults={"name": row["name"][:200], "status": STATUS.get(row.get("effective_status"), "off")},
            )
    today = timezone.localdate()
    span = f'{{"since":"{today - timedelta(days=days - 1)}","until":"{today}"}}'
    fields = "campaign_id,campaign_name,adset_id,adset_name,spend,clicks,impressions,actions"
    for row in pages(f"act_{account}/insights", {"level": "adset", "fields": fields, "time_range": span, "time_increment": 1}, limit=20000):
        ad_set = ad_sets.get(row["adset_id"]) or find_ad_set(row["campaign_id"], row["campaign_name"], row["adset_id"], row["adset_name"])[1]
        DailyStat.objects.update_or_create(
            ad_set=ad_set, date=date.fromisoformat(row["date_start"]),
            defaults={
                "spend": row.get("spend", 0), "clicks": row.get("clicks", 0), "impressions": row.get("impressions", 0),
                "leads": count_leads(row.get("actions")),
            },
        )


def find_ad_set(campaign_id, campaign_name, ad_set_id, ad_set_name, platform="meta"):
    from ads.models import AdSet, Campaign

    if not campaign_id:
        return None, None
    campaign, _ = Campaign.objects.get_or_create(
        platform=platform, external_id=str(campaign_id), defaults={"name": (campaign_name or f"Campaign {campaign_id}")[:200]}
    )
    if not ad_set_id:
        return campaign, None
    ad_set, _ = AdSet.objects.get_or_create(
        campaign=campaign, external_id=str(ad_set_id), defaults={"name": (ad_set_name or f"Ad set {ad_set_id}")[:200]}
    )
    return campaign, ad_set


def set_status(external_id, status):
    call(external_id, {"status": "ACTIVE" if status == "active" else "PAUSED"}, method="POST")


def check():
    """The steps behind 'Test connection'. Stops at the first step that fails."""
    config = _connection().config
    steps = []

    def step(label, work):
        try:
            steps.append({"label": label, "ok": True, "detail": work() or ""})
            return True
        except GraphError as error:
            steps.append({"label": label, "ok": False, "detail": str(error)})
            return False

    if not step("Access token works", lambda: call("me", {"fields": "name"}).get("name")):
        return steps
    if not step("Facebook Page found", lambda: call(config.get("page_id") or "0", {"fields": "name"}, token=page_token()).get("name")):
        return steps

    def subscribe():
        call(f"{config['page_id']}/subscribed_apps", {"subscribed_fields": "leadgen,messages"}, token=page_token(), method="POST")

    def subscribe_leads_only():
        call(f"{config['page_id']}/subscribed_apps", {"subscribed_fields": "leadgen"}, token=page_token(), method="POST")
        return "Form leads only. Messages need the pages_messaging permission."

    def live():
        try:
            return subscribe()
        except GraphError:
            return subscribe_leads_only()

    step("Live delivery from the Page is on", live)
    if config.get("ad_account_id"):
        account = config["ad_account_id"].removeprefix("act_")
        step("Ad account found", lambda: call(f"act_{account}", {"fields": "name"}).get("name"))
    return steps


def check_whatsapp(config):
    number = call(config["phone_number_id"], {"fields": "display_phone_number,verified_name"})
    call(f"{config['waba_id']}/subscribed_apps", method="POST")
    return f"{number.get('verified_name', '')} {number.get('display_phone_number', '')}".strip()


def moment(value):
    """Meta writes time as '2026-12-16T08:49:14+0000', as seconds, or as milliseconds."""
    try:
        if isinstance(value, str) and not value.isdigit():
            return datetime.strptime(value, "%Y-%m-%dT%H:%M:%S%z")
        number = int(value)
        return datetime.fromtimestamp(number / 1000 if number > 10**11 else number, tz=timezone.get_current_timezone())
    except (TypeError, ValueError, OverflowError, OSError):
        return timezone.now()
