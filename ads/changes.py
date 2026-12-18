"""Changes that wait for the owner's yes."""
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from accounts.models import User
from leads import alerts, work
from leads.models import Lead, Status

from .models import AdSet, Campaign, ChangeRequest

WORDS = {"active": "Turn on", "paused": "Pause"}


def propose_ad_change(*, campaign=None, ad_set=None, status, asked_by, reason=""):
    target = ad_set or campaign
    if status not in WORDS:
        raise ValidationError({"detail": "Only pause or turn on is possible."})
    platform = (ad_set.campaign if ad_set else campaign).platform
    if platform != "meta":
        raise ValidationError({"detail": "Google Ads campaigns can only be changed in Google Ads itself."})
    if target.status == status:
        raise ValidationError({"detail": f"{target.name} is already {target.get_status_display().lower()}."})
    what = f"ad set “{ad_set.name}” in {ad_set.campaign.name}" if ad_set else f"campaign “{campaign.name}”"
    return _create(
        kind="ad_set_status" if ad_set else "campaign_status", campaign=None if ad_set else campaign, ad_set=ad_set,
        old_value=target.status, new_value=status, summary=f"{WORDS[status]} {what}", reason=reason, asked_by=asked_by,
        is_sample=(ad_set.campaign if ad_set else campaign).is_sample,
    )


def propose_lead_change(*, lead, status=None, person=None, asked_by, reason=""):
    if status:
        if status not in Status.values:
            raise ValidationError({"detail": f"Status must be one of: {', '.join(Status.values)}."})
        if status == lead.status:
            raise ValidationError({"detail": f"{lead.name} already has this status."})
        return _create(
            kind="lead_status", lead=lead, old_value=lead.status, new_value=status, asked_by=asked_by, reason=reason,
            summary=f"Change {lead.name} from {lead.get_status_display()} to {Status(status).label}", is_sample=lead.is_sample,
        )
    if not person:
        raise ValidationError({"detail": "Give a status or a person."})
    return _create(
        kind="lead_assign", lead=lead, old_value=str(lead.assigned_to_id or ""), new_value=str(person.pk), asked_by=asked_by,
        reason=reason, summary=f"Give {lead.name} to {person.name} for follow-up", is_sample=lead.is_sample,
    )


def _create(**values):
    same = {k: values.get(k) for k in ("kind", "campaign", "ad_set", "lead", "new_value")}
    waiting = ChangeRequest.objects.filter(status="pending", **same).first()
    if waiting:
        return waiting
    values["reason"] = values["reason"][:500]
    values["summary"] = values["summary"][:300]
    change = ChangeRequest.objects.create(**values)
    alerts.tell(alerts.owners(), "change", f"{change.asked_by} asks: {change.summary}")
    return change


def decide(change_id, yes, user):
    """The owner's yes or no. The status moves first, so a double click can never run a change twice."""
    claimed = ChangeRequest.objects.filter(pk=change_id, status="pending").update(
        status="done" if yes else "rejected", decided_by=user, decided_at=timezone.now()
    )
    if not claimed:
        raise ValidationError({"detail": "This change was already decided."})
    change = ChangeRequest.objects.select_related("campaign", "ad_set__campaign", "lead").get(pk=change_id)
    if yes:
        try:
            _apply(change, user)
        except (ValidationError, ChangeFailed) as error:
            change.status = "failed"
            change.error = str(error.args[0] if isinstance(error, ChangeFailed) else _first(error.detail))[:300]
            change.save(update_fields=["status", "error"])
    return change


class ChangeFailed(Exception):
    pass


def _first(detail):
    while isinstance(detail, (dict, list)):
        detail = next(iter(detail.values())) if isinstance(detail, dict) else detail[0]
    return detail


def _apply(change, user):
    if change.kind in ("campaign_status", "ad_set_status"):
        target = change.ad_set or change.campaign
        campaign = change.ad_set.campaign if change.ad_set else change.campaign
        if not campaign.is_sample:  # sample campaigns exist only here, not at Meta
            from connections import meta

            try:
                meta.set_status(target.external_id, change.new_value)
            except meta.GraphError as error:
                raise ChangeFailed(f"Meta said no: {error}")
        target.status = change.new_value
        target.save(update_fields=["status"])
        return
    with transaction.atomic():
        lead = Lead.objects.select_for_update().get(pk=change.lead_id)
        if change.kind == "lead_status":
            work.set_status(lead, change.new_value, user, "")
        else:
            work.set_person(lead, change.new_value, user)
        lead.save()


def find_person(name):
    people = list(User.objects.filter(is_active=True, name__icontains=name.strip())) if name.strip() else []
    return people[0] if len(people) == 1 else None


def find_target(campaign_id=None, ad_set_id=None):
    if ad_set_id:
        return {"ad_set": AdSet.objects.select_related("campaign").filter(pk=ad_set_id).first()}
    return {"campaign": Campaign.objects.filter(pk=campaign_id).first()}
