"""Every source hands its lead to save_lead(). Nothing else creates leads."""
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from django.db import connection, transaction
from django.db.models import Count, Q
from django.utils import timezone

from accounts.models import Role, User

from . import alerts, phones
from .models import CHAT_SOURCES, OPEN_STATUSES, Activity, Kind, Lead, Preferences, Source

CHAT_REOPEN_DAYS = 7  # a chat message this soon after closing still belongs to the same lead


@dataclass
class Incoming:
    source: str
    name: str = ""
    mobile: str = ""
    email: str = ""
    town: str = ""
    kind: str = ""  # empty = work it out from the ad, form and answers
    ad_or_form: str = ""
    campaign: object = None
    ad_set: object = None
    answers: list = field(default_factory=list)
    contact_ref: str = ""
    message: str = ""
    received_at: datetime | None = None
    actor: object = None


def guess_kind(incoming, prefs):
    words = [w.strip().lower() for w in prefs.hiring_words.split(",") if w.strip()]
    texts = [incoming.ad_or_form, incoming.message, getattr(incoming.campaign, "name", ""), getattr(incoming.ad_set, "name", "")]
    texts += [f"{a.get('q', '')} {a.get('a', '')}" for a in incoming.answers]
    text = " ".join(texts).lower()
    if any(re.search(rf"\b{re.escape(word)}", text) for word in words):
        return Kind.HIRING
    return Kind.SERVICE


def pick_person(kind, prefs):
    rule = prefs.assign_hiring if kind == Kind.HIRING else prefs.assign_service
    people = User.objects.filter(is_active=True)
    if rule == "share":
        roles = [role.pk for role in Role.objects.filter(is_owner=False) if role.may("share") and role.sees in ("all", "own", kind)]
        return (
            people.filter(role__in=roles)
            .annotate(open_leads=Count("leads", filter=Q(leads__status__in=OPEN_STATUSES)))
            .order_by("open_leads", "id")
            .first()
        )
    return people.filter(pk=rule).first() if rule.isdigit() else None


def _lock(*parts):
    """Two copies of one enquiry can arrive at the same moment. SQLite already writes one at a time."""
    if connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ["|".join(parts)])


def _existing(incoming, kind):
    """The lead this enquiry belongs to, if the person is already in the list."""
    is_chat = incoming.source in CHAT_SOURCES
    open_leads = Lead.objects.filter(status__in=OPEN_STATUSES, is_sample=False)
    if is_chat:
        sender = Q(source=incoming.source, contact_ref=incoming.contact_ref) if incoming.contact_ref else Q(pk=None)
        if incoming.mobile:
            sender |= Q(mobile=incoming.mobile)
        recent = timezone.now() - timedelta(days=CHAT_REOPEN_DAYS)
        return (
            Lead.objects.filter(sender, is_sample=False)
            .filter(Q(status__in=OPEN_STATUSES) | Q(closed_at__gte=recent))
            .first()
        )
    if incoming.mobile:
        return open_leads.filter(mobile=incoming.mobile, kind=kind).first()
    if incoming.email:
        return open_leads.filter(email__iexact=incoming.email, kind=kind).first()
    return None


@transaction.atomic
def save_lead(incoming):
    """Returns (lead, created). A person who enquires again gets a new line on the same lead, not a second lead."""
    prefs = Preferences.load()
    now = timezone.now()
    incoming.received_at = min(incoming.received_at or now, now)
    incoming.mobile = phones.normalise(incoming.mobile) or phones.find_in_text(incoming.message)
    incoming.email = (incoming.email or "").strip()[:160]
    kind = incoming.kind if incoming.kind in Kind.values else guess_kind(incoming, prefs)
    label = Source(incoming.source).label

    _lock(incoming.source if incoming.contact_ref else "", incoming.contact_ref or incoming.mobile or incoming.email)
    lead = _existing(incoming, kind)
    if lead:
        return _add_to(lead, incoming, label), False

    lead = Lead.objects.create(
        name=(incoming.name or "").strip()[:120] or "Name not given",
        mobile=incoming.mobile,
        email=incoming.email,
        town=(incoming.town or "").strip()[:80],
        kind=kind,
        source=incoming.source,
        ad_or_form=(incoming.ad_or_form or "").strip()[:200],
        campaign=incoming.campaign,
        ad_set=incoming.ad_set,
        answers=incoming.answers,
        contact_ref=incoming.contact_ref[:80],
        assigned_to=pick_person(kind, prefs),
        first_received_at=incoming.received_at,
        received_at=incoming.received_at,
    )
    arrived = "Added by hand" if incoming.source == Source.MANUAL else f"Arrived from {label}"
    Activity.objects.create(lead=lead, kind="arrived", text=arrived, created_at=incoming.received_at, actor=incoming.actor)
    if incoming.message:
        Activity.objects.create(lead=lead, kind="message", text=incoming.message[:4000], created_at=incoming.received_at)
    if lead.assigned_to:
        Activity.objects.create(lead=lead, kind="assign", text=f"Follow-up by {lead.assigned_to.name}", created_at=incoming.received_at)
    alerts.new_lead(lead, prefs, skip_user=incoming.actor)
    return lead, True


def _add_to(lead, incoming, label):
    is_chat = incoming.source in CHAT_SOURCES
    quiet = is_chat and lead.received_at > incoming.received_at - timedelta(hours=1)
    if is_chat:
        Activity.objects.create(lead=lead, kind="message", text=incoming.message[:4000] or "(photo or file)", created_at=incoming.received_at)
    else:
        via = f", {incoming.ad_or_form}" if incoming.ad_or_form else ""
        Activity.objects.create(lead=lead, kind="repeat", text=f"Enquired again from {label}{via}", created_at=incoming.received_at)
        lead.enquiries += 1
    known = {a.get("q") for a in lead.answers}
    lead.answers = lead.answers + [a for a in incoming.answers if a.get("q") not in known]
    for name in ("mobile", "email", "town", "ad_or_form", "contact_ref"):
        if not getattr(lead, name) and getattr(incoming, name):
            setattr(lead, name, getattr(incoming, name))
    for name in ("campaign", "ad_set"):
        if getattr(lead, f"{name}_id") is None and getattr(incoming, name):
            setattr(lead, name, getattr(incoming, name))
    lead.received_at = max(lead.received_at, incoming.received_at)
    lead.reminded_at = None
    lead.save()
    if not quiet:
        alerts.enquired_again(lead, label, wrote=is_chat)
    return lead
