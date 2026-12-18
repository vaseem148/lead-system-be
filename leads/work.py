"""What people do with a lead. Every change writes one line of history."""
from datetime import datetime, time, timedelta
from urllib.parse import quote

from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework.exceptions import ValidationError

from accounts.models import User

from . import phones
from .models import OPEN_STATUSES, Activity, Kind, Preferences, Status

DAY_STARTS, DAY_ENDS = time(10, 0), time(19, 0)


def note(lead, kind, text, actor=None):
    return Activity.objects.create(lead=lead, kind=kind, text=text, actor=actor)


def next_call_time(after):
    """Two hours from now, or 10 AM the next morning when that is too late to ring someone."""
    local = timezone.localtime(after)
    if local.time() < DAY_STARTS:
        return timezone.make_aware(datetime.combine(local.date(), DAY_STARTS))
    if local.time() > DAY_ENDS:
        return timezone.make_aware(datetime.combine(local.date() + timedelta(days=1), DAY_STARTS))
    return after


def set_status(lead, status, actor=None, reason=""):
    if status not in Status.values:
        raise ValidationError({"status": "Unknown status."})
    if status == lead.status:
        return
    before = lead.get_status_display()
    lead.status = status
    text = f"{before} → {lead.get_status_display()}"
    if status == Status.LOST:
        lead.lost_reason = reason.strip()[:120]
        text += f": {lead.lost_reason}" if lead.lost_reason else ""
    if status in OPEN_STATUSES:
        lead.closed_at = None
        lead.lost_reason = ""
    else:
        lead.closed_at = timezone.now()
        lead.follow_up_at = None
    if status != Status.NEW and not lead.first_contact_at:
        lead.first_contact_at = timezone.now()
    note(lead, "status", text, actor)


def set_person(lead, person_id, actor=None):
    person = None
    if person_id not in (None, "", 0):
        person = User.objects.filter(pk=person_id, is_active=True).first()
        if not person:
            raise ValidationError({"assigned_to": "This person is not in the team any more."})
    if person == lead.assigned_to:
        return
    lead.assigned_to = person
    note(lead, "assign", f"Follow-up by {person.name}" if person else "Follow-up by nobody", actor)


def when(value):
    moment = parse_datetime(str(value)) if value else None
    if value and not moment:
        raise ValidationError({"follow_up_at": "This is not a date and time."})
    return timezone.make_aware(moment) if moment and timezone.is_naive(moment) else moment


def set_follow_up(lead, value, actor=None):
    moment = when(value)
    if moment == lead.follow_up_at:
        return
    if moment and lead.status not in OPEN_STATUSES:
        raise ValidationError({"follow_up_at": "This lead is closed. Change the status first."})
    lead.follow_up_at = moment
    note(lead, "follow_up", f"Follow up on {nice_time(moment)}" if moment else "Follow-up removed", actor)


def nice_time(moment):
    local = timezone.localtime(moment)
    return f"{local:%a} {local.day} {local:%b}, {local.hour % 12 or 12}:{local:%M %p}"


def edit(lead, data, actor):
    """The owner can correct what came in from the form."""
    changed = []
    for field, size in (("name", 120), ("town", 80), ("email", 160)):
        if field in data and str(data[field]).strip() != getattr(lead, field):
            setattr(lead, field, str(data[field]).strip()[:size])
            changed.append(field)
    if not lead.name:
        raise ValidationError({"name": "Enter a name."})
    if "mobile" in data:
        mobile = phones.normalise(data["mobile"])
        if data["mobile"] and not mobile:
            raise ValidationError({"mobile": "Enter a 10-digit mobile number."})
        if mobile != lead.mobile:
            lead.mobile = mobile
            changed.append("mobile")
    if data.get("kind") in Kind.values and data["kind"] != lead.kind:
        lead.kind = data["kind"]
        changed.append("type")
    if changed:
        note(lead, "edit", f"Changed {', '.join(changed)}", actor)


OUTCOMES = {
    "interested": (Status.INTERESTED, "Spoke: interested"),
    "later": (Status.CALLED, "Spoke: call back later"),
    "no_answer": (Status.CALLED, "No answer"),
    "won": (Status.WON, "Spoke: hired or won"),
    "lost": (Status.LOST, "Spoke: not interested"),
}


def record_outcome(lead, outcome, data, actor):
    """One tap after a call: writes the history, moves the status and plans the next call."""
    if outcome not in OUTCOMES:
        raise ValidationError({"outcome": "Unknown call result."})
    status, text = OUTCOMES[outcome]
    extra = str(data.get("note", "")).strip()[:1000]
    now = timezone.now()
    lead.first_contact_at = lead.first_contact_at or now
    note(lead, "call", f"{text}. {extra}" if extra else text, actor)
    # "No answer" never moves an interested lead backwards.
    if not (status == Status.CALLED and lead.status == Status.INTERESTED):
        set_status(lead, status, actor, reason=str(data.get("reason", "")))
    if outcome in ("no_answer", "later"):
        default = next_call_time(now + timedelta(hours=2)) if outcome == "no_answer" else tomorrow_morning()
        set_follow_up(lead, data.get("follow_up_at") or default.isoformat(), actor)
    elif outcome == "interested":
        set_follow_up(lead, data.get("follow_up_at"), actor)


def tomorrow_morning():
    return timezone.make_aware(datetime.combine(timezone.localdate() + timedelta(days=1), DAY_STARTS))


def contact_link(lead, channel, actor):
    """Gives out the number for one call or chat, and writes down who asked for it."""
    if not lead.mobile:
        raise ValidationError({"detail": "This lead has no mobile number yet."})
    if channel == "call":
        note(lead, "call", "Opened the number to call", actor)
        url = f"tel:{lead.mobile}"
    elif channel == "whatsapp":
        prefs = Preferences.load()
        text = (prefs.wa_hiring if lead.kind == Kind.HIRING else prefs.wa_service).replace("{name}", lead.name.split(" ")[0] if lead.name != "Name not given" else "")
        note(lead, "whatsapp", "Opened WhatsApp", actor)
        url = f"https://wa.me/{lead.mobile.lstrip('+')}?text={quote(text.replace('  ', ' '))}"
    else:
        raise ValidationError({"channel": "Use call or whatsapp."})
    if not lead.first_contact_at:
        lead.first_contact_at = timezone.now()
        lead.save(update_fields=["first_contact_at", "updated_at"])
    return url
