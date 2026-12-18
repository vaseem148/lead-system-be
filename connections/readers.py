"""Turns one delivery into an Incoming lead. Every outside format is read here and nowhere else."""
import re
from datetime import datetime

from django.utils import timezone

from leads.ingest import Incoming
from leads.models import Source

from . import meta


class Skip(Exception):
    """A delivery that is fine but is not a lead, for example a test."""


def words(name):
    return re.sub(r"\s+", " ", str(name).replace("_", " ")).strip().capitalize()


NAME = {"full_name", "name", "your_name"}
MOBILE = {"phone_number", "phone", "mobile", "mobile_number", "whatsapp_number", "contact_number", "work_phone_number"}
EMAIL = {"email", "work_email", "email_address"}
TOWN = {"city", "town", "location", "your_city", "your_town", "district"}


def sort_fields(pairs):
    """Splits form fields into name, mobile, email, town and the other answers."""
    found, parts, answers = {"name": "", "mobile": "", "email": "", "town": ""}, {}, []
    for key, value in pairs:
        plain, value = str(key).strip().lower().rstrip("?").replace(" ", "_"), str(value).strip()
        if not value:
            continue
        for slot, names in (("name", NAME), ("mobile", MOBILE), ("email", EMAIL), ("town", TOWN)):
            if plain in names and not found[slot]:
                found[slot] = value
                break
        else:
            if plain in ("first_name", "last_name"):
                parts[plain] = value
            else:
                answers.append({"q": words(key)[:120], "a": value.replace("_", " ")[:1000]})
    if not found["name"]:
        found["name"] = f"{parts.get('first_name', '')} {parts.get('last_name', '')}".strip()
    return found, answers[:30]


# Meta ----------------------------------------------------------------------------------------------------------------


def meta_lead(payload):
    # The live delivery only carries the id. A lead found by the regular check already has all fields.
    lead = payload if "field_data" in payload else meta.get_lead(payload["leadgen_id"])
    pairs = [(f.get("name", ""), ", ".join(str(v) for v in f.get("values", []))) for f in lead.get("field_data", [])]
    if any("<test lead" in value for _, value in pairs):
        raise Skip("Test lead from Meta. The connection works.")
    found, answers = sort_fields(pairs)
    campaign, ad_set = meta.find_ad_set(
        lead.get("campaign_id"), lead.get("campaign_name"), lead.get("adset_id"), lead.get("adset_name")
    )
    form = lead.get("form_name") or meta.form_name(lead.get("form_id", "0"))
    return Incoming(
        source=Source.INSTAGRAM_FORM if lead.get("platform") == "ig" else Source.FACEBOOK_FORM,
        ad_or_form=form or lead.get("ad_name", ""), campaign=campaign, ad_set=ad_set, answers=answers,
        received_at=meta.moment(lead.get("created_time")), **found,
    )


def page_message(payload, instagram=False):
    sender = payload["sender"]["id"]
    message = payload.get("message", {})
    referral = payload.get("referral") or message.get("referral") or {}
    return Incoming(
        source=Source.INSTAGRAM_DM if instagram else Source.MESSENGER,
        name=meta.person_name(sender, instagram), contact_ref=sender, message=message.get("text", ""),
        ad_or_form=(referral.get("ads_context_data") or {}).get("ad_title", ""),
        received_at=meta.moment(payload.get("timestamp")),
    )


def whatsapp_message(payload):
    message = payload["message"]
    kind = message.get("type", "text")
    content = message.get(kind) if isinstance(message.get(kind), dict) else {}
    text = content.get("body") or content.get("text") or content.get("caption") or f"({kind})"
    return Incoming(
        source=Source.WHATSAPP, name=payload.get("name", ""), mobile=f"+{message['from']}", contact_ref=message["from"],
        message=str(text), ad_or_form=(message.get("referral") or {}).get("headline", ""),
        received_at=meta.moment(message.get("timestamp")),
    )


# Google Ads ----------------------------------------------------------------------------------------------------------


def google_lead(payload):
    if payload.get("is_test"):
        raise Skip("Test lead from Google. The connection works.")
    columns = {c.get("column_id") or c.get("column_name", ""): c.get("string_value", "") for c in payload.get("user_column_data", [])}

    def take(*names):
        values = [columns.pop(name, "") for name in names]
        return next((value for value in values if value), "")

    first, last = take("FIRST_NAME"), take("LAST_NAME")
    campaign, ad_set = meta.find_ad_set(payload.get("campaign_id"), "", payload.get("adgroup_id"), "", platform="google")
    return Incoming(
        source=Source.GOOGLE_ADS, name=take("FULL_NAME") or f"{first} {last}".strip(),
        mobile=take("PHONE_NUMBER", "PHONE_NUMBER_VERIFIED", "WORK_PHONE"), email=take("EMAIL", "WORK_EMAIL"),
        town=take("CITY", "REGION"), campaign=campaign, ad_set=ad_set, ad_or_form=campaign.name if campaign else "",
        answers=[{"q": words(q.lower())[:120], "a": str(a)[:1000]} for q, a in columns.items() if a][:30],
    )


# IndiaMART -----------------------------------------------------------------------------------------------------------

INDIAMART_TYPES = {"W": "Direct enquiry", "B": "Buy lead", "P": "Phone call", "BIZ": "Catalogue view", "WA": "WhatsApp enquiry"}
INDIAMART_ANSWERS = [
    ("Product", "QUERY_PRODUCT_NAME"), ("Category", "QUERY_MCAT_NAME"), ("Company", "SENDER_COMPANY"),
    ("Address", "SENDER_ADDRESS"), ("Pincode", "SENDER_PINCODE"), ("Call duration", "CALL_DURATION"),
]


def indiamart_lead(payload):
    def first(*names):
        return next((str(payload[name]) for name in names if payload.get(name)), "")

    try:
        received = timezone.make_aware(datetime.strptime(first("QUERY_TIME"), "%Y-%m-%d %H:%M:%S"))
    except ValueError:
        received = None
    return Incoming(
        source=Source.INDIAMART, kind="service", name=first("SENDER_NAME"),
        mobile=first("SENDER_MOBILE", "SENDER_PHONE", "SENDER_MOBILE_ALT"), email=first("SENDER_EMAIL"),
        town=first("SENDER_CITY", "SENDER_STATE"), ad_or_form=INDIAMART_TYPES.get(payload.get("QUERY_TYPE"), "Enquiry"),
        message=re.sub(r"<br\s*/?>", "\n", first("QUERY_MESSAGE", "SUBJECT")),
        answers=[{"q": q, "a": str(payload[key])[:1000]} for q, key in INDIAMART_ANSWERS if payload.get(key)],
        received_at=received,
    )


# Website -------------------------------------------------------------------------------------------------------------

NOT_ANSWERS = {"message", "kind", "form", "page", "seconds", "company_site"}


def website_lead(payload):
    found, answers = sort_fields((k, v) for k, v in payload.items() if k not in NOT_ANSWERS)
    return Incoming(
        source=Source.WEBSITE, kind=str(payload.get("kind", "")).lower(), message=str(payload.get("message", "")),
        ad_or_form=str(payload.get("form") or "Website form"), answers=answers, **found,
    )


READERS = {
    "meta": meta_lead,
    "messenger": page_message,
    "instagram_dm": lambda payload: page_message(payload, instagram=True),
    "whatsapp": whatsapp_message,
    "google_ads": google_lead,
    "indiamart": indiamart_lead,
    "website": website_lead,
}
