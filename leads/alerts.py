"""Tells people about leads: the bell in the app, and the team chat (Slack or Google Chat)."""
from datetime import datetime, time, timedelta
from urllib.parse import urlparse

import requests
from django.conf import settings
from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

from accounts.models import User

from . import secrets
from .models import OPEN_STATUSES, ChatMessage, Lead, Notification, Preferences, Status

CHAT_HOSTS = {"hooks.slack.com", "chat.googleapis.com"}


def chat_address_ok(url):
    parts = urlparse(url)
    return parts.scheme == "https" and parts.hostname in CHAT_HOSTS and parts.port in (None, 443)


def owners():
    return list(User.objects.filter(is_active=True, role__is_owner=True))


def tell(people, kind, text, lead=None):
    unique = {person.pk: person for person in people if person}
    Notification.objects.bulk_create(
        [Notification(user=person, kind=kind, text=text[:300], lead=lead) for person in unique.values()]
    )


def chat(text, prefs=None):
    prefs = prefs or Preferences.load()
    if prefs.chat_webhook:
        ChatMessage.objects.create(text=text)


def _about(lead):
    place = f", {lead.town}" if lead.town else ""
    return f"{lead.name}{place}"


def new_lead(lead, prefs, skip_user=None):
    if not prefs.notify_new:
        return
    text = f"New {lead.get_kind_display().lower()} lead: {_about(lead)} ({lead.get_source_display()})"
    people = [p for p in [*owners(), lead.assigned_to] if p and p != skip_user]
    tell(people, "new_lead", text, lead)
    # No mobile number in the chat: not everyone there may see it.
    chat(f"{text}\n{settings.PUBLIC_URL}/?lead={lead.pk}", prefs)


def enquired_again(lead, label, wrote=False):
    if Preferences.load().notify_new:
        what = "wrote again" if wrote else "enquired again"
        tell([lead.assigned_to, *owners()], "new_lead", f"{_about(lead)} {what} ({label})", lead)


def waiting_leads(prefs, now=None):
    """New leads nobody called within the owner's limit."""
    now = now or timezone.now()
    hours = prefs.reminder_hours or 4
    return Q(status=Status.NEW, received_at__lte=now - timedelta(hours=hours))


@transaction.atomic
def send_reminders(now=None):
    """Run every minute by the worker. Each lead is mentioned once, then again only after something changes.

    Leads are marked before anybody is told, so two workers (while a new version starts) never tell it twice."""
    now = now or timezone.now()
    prefs = Preferences.load()
    if prefs.reminder_hours:
        late = [
            lead
            for lead in Lead.objects.filter(waiting_leads(prefs, now), reminded_at=None, follow_up_at=None, is_sample=False)
            .select_related("assigned_to")[:200]
            if Lead.objects.filter(pk=lead.pk, reminded_at=None).update(reminded_at=now)
        ]
        if late:
            for person in {lead.assigned_to for lead in late if lead.assigned_to}:
                mine = [lead for lead in late if lead.assigned_to == person]
                _remind([person], mine, prefs)
            _remind([o for o in owners() if o not in {lead.assigned_to for lead in late}], late, prefs)
            names = ", ".join(lead.name for lead in late[:5]) + (f" and {len(late) - 5} more" if len(late) > 5 else "")
            chat(f"Not called for {prefs.reminder_hours} hours: {names}\n{settings.PUBLIC_URL}/?queue=action", prefs)

    not_told = Q(follow_up_notified_at=None) | Q(follow_up_notified_at__lt=F("follow_up_at"))
    due = Lead.objects.filter(
        not_told,
        follow_up_at__lte=now,
        status__in=OPEN_STATUSES,
        is_sample=False,
    ).select_related("assigned_to")[:200]
    for lead in due:
        if Lead.objects.filter(not_told, pk=lead.pk).update(follow_up_notified_at=now):
            tell([lead.assigned_to] if lead.assigned_to else owners(), "follow_up", f"Follow up now: {_about(lead)}", lead)


def _remind(people, leads, prefs):
    if len(leads) == 1:
        tell(people, "reminder", f"Not called for {prefs.reminder_hours} hours: {_about(leads[0])}", leads[0])
    else:
        tell(people, "reminder", f"{len(leads)} new leads not called for {prefs.reminder_hours} hours")


def summary_text(day):
    from ads.models import DailyStat

    start = timezone.make_aware(datetime.combine(day, time.min))
    leads = Lead.objects.filter(is_sample=False)
    today = leads.filter(received_at__gte=start, received_at__lt=start + timedelta(days=1))
    total, hiring = today.count(), today.filter(kind="hiring").count()
    lines = [f"Today: {total} new lead{'' if total == 1 else 's'} ({hiring} hiring, {total - hiring} service)."]
    lines.append(f"Not called yet: {leads.filter(status=Status.NEW).count()}.")
    won = leads.filter(status=Status.WON, closed_at__gte=start).count()
    if won:
        lines.append(f"Hired or won: {won}.")
    stats = DailyStat.objects.filter(date=day, ad_set__campaign__is_sample=False)
    spent = sum(s.spend for s in stats)
    if spent:
        ad_leads = sum(s.leads for s in stats)
        lines.append(f"Ads: ₹{spent:,.0f} spent" + (f", ₹{spent / ad_leads:,.0f} per lead." if ad_leads else ", no leads."))
    return " ".join(lines)


def send_daily_summary(now=None):
    prefs = Preferences.load()
    local = timezone.localtime(now or timezone.now())
    if not prefs.daily_summary or prefs.last_summary_on == local.date() or local.time() < prefs.daily_summary_time:
        return
    # update() as a claim, so two workers can never send the same summary twice
    claimed = Preferences.objects.filter(pk=prefs.pk).exclude(last_summary_on=local.date()).update(last_summary_on=local.date())
    if claimed:
        text = summary_text(local.date())
        tell(owners(), "summary", text)
        chat(text, prefs)


def send_chat_messages(now=None):
    now = now or timezone.now()
    waiting = ChatMessage.objects.filter(sent_at=None, tries__lt=6, next_try_at__lte=now).order_by("id")[:20]
    if not waiting:
        return
    url = secrets.unseal(Preferences.load().chat_webhook)
    for message in waiting:
        tries = message.tries + 1
        again = now + timedelta(minutes=2**tries)
        # update() as a claim, so two workers can never send the same message twice
        mine = ChatMessage.objects.filter(pk=message.pk, sent_at=None, tries=message.tries)
        if mine.update(tries=tries, next_try_at=again):
            error = post_to_chat(url, message.text) if url else "No chat address saved"
            ChatMessage.objects.filter(pk=message.pk).update(error=error, sent_at=None if error else now)


def post_to_chat(url, text):
    """Slack and Google Chat both take {"text": ...}. Returns an error text, or '' when it worked."""
    if not chat_address_ok(url):
        return "Only Slack and Google Chat webhook addresses work here."
    try:
        answer = requests.post(url, json={"text": text}, timeout=8, allow_redirects=False)
    except requests.RequestException:
        return "The chat service did not answer."
    return "" if answer.ok else f"The chat service said no (code {answer.status_code})."
