"""Filters, counts and the shape of a lead in the API. What a role may not see is left out here, on the server."""
from datetime import datetime, time, timedelta

from django.db.models import Case, Count, IntegerField, Q, Value, When
from django.utils import timezone
from django.utils.dateparse import parse_date
from rest_framework.exceptions import ValidationError

from . import phones
from .alerts import waiting_leads
from .models import OPEN_STATUSES, Kind, Lead, Preferences, Source, Status

QUEUES = {"all", "action", "due", "mine", "unassigned"}
DAYS = {"today": 1, "7": 7, "30": 30, "90": 90}


def day_start(day):
    return timezone.make_aware(datetime.combine(day, time.min))


def since(days):
    """Start of the first day, so 'last 7 days' is today plus the 6 days before it."""
    return day_start(timezone.localdate() - timedelta(days=days - 1))


def action_filter(prefs):
    """Leads to call now: waiting too long, or the follow-up time has come."""
    return waiting_leads(prefs) & Q(follow_up_at=None) | Q(follow_up_at__lte=timezone.now(), status__in=OPEN_STATUSES)


def due_filter():
    end = day_start(timezone.localdate() + timedelta(days=1))
    return Q(follow_up_at__lt=end, status__in=OPEN_STATUSES)


def queue_filter(queue, user, prefs):
    return {
        "action": lambda: action_filter(prefs),
        "due": due_filter,
        "mine": lambda: Q(assigned_to=user, status__in=OPEN_STATUSES),
        "unassigned": lambda: Q(assigned_to=None, status__in=OPEN_STATUSES),
    }[queue]()


def visible(user, role):
    """The leads this person may open at all."""
    if role.is_owner or role.sees == "all":
        return Lead.objects.all()
    own = Q(assigned_to=user)
    return Lead.objects.filter(own if role.sees == "own" else own | Q(kind=role.sees))


def search(leads, text, full):
    text = text.strip()[:80]
    if not text:
        return leads
    found = Q(name__icontains=text) | Q(town__icontains=text) | Q(ad_or_form__icontains=text)
    digits = "".join(c for c in text if c.isdigit())
    if full:
        found |= Q(email__icontains=text)
        if len(digits) >= 3:
            found |= Q(mobile__contains=digits)
    elif len(digits) >= 10:
        # With hidden numbers, a caller is found by the full number. Guessing digit by digit does not work.
        found |= Q(mobile=phones.normalise(text))
    return leads.filter(found)


def filtered(params, user, role, skip=()):
    """skip: filters to leave out, used for the counts beside each filter choice."""
    leads = search(visible(user, role), params.get("q", ""), role.may("numbers"))
    days = params.get("days", "7")
    if params.get("from") or params.get("to"):
        start, end = _day(params.get("from")), _day(params.get("to"))
        if start:
            leads = leads.filter(received_at__gte=day_start(start))
        if end:
            leads = leads.filter(received_at__lt=day_start(end + timedelta(days=1)))
    elif days in DAYS:
        leads = leads.filter(received_at__gte=since(DAYS[days]))
    for name, choices in (("status", Status.values), ("kind", Kind.values), ("source", Source.values)):
        wanted = [v for v in str(params.get(name, "")).split(",") if v in choices]
        if wanted and name not in skip:
            leads = leads.filter(**{f"{name}__in": wanted})
    queue = params.get("queue", "all")
    if queue in QUEUES - {"all"} and "queue" not in skip:
        leads = leads.filter(queue_filter(queue, user, Preferences.load()))
    return leads


def _day(text):
    if not text:
        return None
    try:
        day = parse_date(str(text))
    except ValueError:
        day = None
    if not day:
        raise ValidationError({"detail": "Use a date like 2026-12-16."})
    return day


def ordered(leads, sort, queue="all"):
    if sort == "oldest":
        return leads.order_by("received_at", "id")
    if queue in ("action", "due"):
        # Missed follow-ups first (longest wait on top), then the newest uncalled leads.
        first = Case(When(follow_up_at=None, then=Value(1)), default=Value(0), output_field=IntegerField())
        return leads.order_by(first, "follow_up_at", "-received_at", "-id")
    return leads.order_by("-received_at", "-id")


def counts(leads):
    return leads.aggregate(
        shown=Count("id"),
        new=Count("id", filter=Q(status=Status.NEW)),
        called=Count("id", filter=Q(status=Status.CALLED)),
        interested=Count("id", filter=Q(status=Status.INTERESTED)),
        won=Count("id", filter=Q(status=Status.WON)),
        lost=Count("id", filter=Q(status=Status.LOST)),
    )


def lead_row(lead, full):
    now = timezone.now()
    is_open = lead.status in OPEN_STATUSES
    return {
        "id": lead.id,
        "name": lead.name if full else phones.mask_text(lead.name),
        "mobile": phones.pretty(lead.mobile) if full else phones.masked(lead.mobile),
        "has_mobile": bool(lead.mobile),
        "town": lead.town,
        "kind": lead.kind,
        "source": lead.source,
        "status": lead.status,
        "ad_or_form": lead.ad_or_form,
        "assigned_to": {"id": lead.assigned_to.id, "name": lead.assigned_to.name} if lead.assigned_to else None,
        "follow_up_at": lead.follow_up_at,
        "overdue": bool(is_open and lead.follow_up_at and lead.follow_up_at <= now),
        "enquiries": lead.enquiries,
        "received_at": lead.received_at,
        "is_sample": lead.is_sample,
    }


def lead_detail(lead, user, role):
    full = role.may("numbers")
    hide = (lambda text: text) if full else phones.mask_text
    others = []
    if lead.mobile:
        others = [
            {"id": o.id, "kind": o.kind, "status": o.status, "source": o.source, "received_at": o.received_at}
            for o in visible(user, role).filter(mobile=lead.mobile).exclude(pk=lead.pk)[:5]
        ]
    return lead_row(lead, full) | {
        "email": lead.email if full else phones.masked_email(lead.email),
        "campaign": lead.campaign.name if lead.campaign else "",
        "ad_set": lead.ad_set.name if lead.ad_set else "",
        "answers": [{"q": hide(a.get("q", "")), "a": hide(a.get("a", ""))} for a in lead.answers],
        "lost_reason": hide(lead.lost_reason),
        "first_received_at": lead.first_received_at,
        "first_contact_at": lead.first_contact_at,
        "closed_at": lead.closed_at,
        "other_leads": others,
        "timeline": [
            {
                "id": a.id,
                "kind": a.kind,
                "text": hide(a.text),
                "by": a.actor.name if a.actor else "",
                "at": a.created_at,
            }
            for a in lead.activities.select_related("actor")[:100]
        ],
    }
