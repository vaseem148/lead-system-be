"""Saves each delivery first, then works on it. A failure never loses a lead: the worker tries again."""
import logging
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from leads import alerts
from leads.ingest import save_lead

from . import meta
from .models import Connection, InboundEvent
from .readers import READERS, Skip

log = logging.getLogger("leads.inbound")
MAX_TRIES = 8


def receive(source, external_id, payload, *, spam=""):
    """Returns the lead, or None. A delivery with a known id is ignored, because senders repeat themselves."""
    now = timezone.now()
    try:
        with transaction.atomic():
            event = InboundEvent.objects.create(
                source=source, external_id=str(external_id)[:120], payload=payload,
                status="spam" if spam else "pending", error=spam,
                next_try_at=now + timedelta(minutes=1),  # the worker waits, so it never races with this request
            )
    except IntegrityError:
        return None
    return None if spam else work_on(event)


def work_on(event):
    event.tries += 1
    connection = Connection.get(event.source)
    try:
        incoming = READERS[event.source](event.payload)
        with transaction.atomic():
            lead, _ = save_lead(incoming)
            event.lead, event.status, event.error = lead, "done", ""
            event.save()
    except Skip as skip:
        event.status, event.error = "ignored", str(skip)
        event.save()
    except Exception as error:  # whatever went wrong, the delivery stays here and is tried again
        expected = isinstance(error, meta.GraphError)
        if not expected:
            log.exception("Delivery %s from %s could not be read", event.pk, event.source)
        event.lead, event.status = None, "pending"
        event.error = str(error)[:300] if expected else f"This delivery could not be read ({type(error).__name__})."
        event.next_try_at = timezone.now() + timedelta(minutes=min(2**event.tries, 240))
        if event.tries >= MAX_TRIES:
            event.status = "failed"
            alerts.tell(alerts.owners(), "problem", f"A lead from {event.source} could not be saved. See Connections.")
        event.save()
        connection.failed(event.error)
        return None
    Connection.objects.filter(pk=connection.pk).update(last_event_at=timezone.now(), last_error="", last_error_at=None)
    return event.lead


def retry_waiting():
    now = timezone.now()
    for event in InboundEvent.objects.filter(status="pending", next_try_at__lte=now).order_by("id")[:50]:
        # update() as a claim, so two workers never work on the same delivery
        if InboundEvent.objects.filter(pk=event.pk, status="pending", next_try_at=event.next_try_at).update(next_try_at=now + timedelta(minutes=10)):
            work_on(event)


def forget_old():
    """Raw deliveries hold personal details. The lead keeps what is needed, so the raw copy goes after 30 days."""
    old = timezone.now() - timedelta(days=30)
    InboundEvent.objects.filter(~Q(status="pending"), received_at__lt=old).exclude(payload={}).update(payload={})


def catch_up_meta():
    """Asks Meta for recent form leads, in case a live delivery was missed."""
    connection = Connection.get("meta")
    since = (connection.last_ok_at or timezone.now() - timedelta(days=7)) - timedelta(hours=6)
    found = 0
    for lead in meta.new_leads(since):
        if not InboundEvent.objects.filter(source="meta", external_id=lead["id"]).exists():
            receive("meta", lead["id"], lead)
            found += 1
    return found
