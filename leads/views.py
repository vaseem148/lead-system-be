import secrets as random
from datetime import timedelta

from django.db import transaction
from django.db.models import Count, Max
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.dateparse import parse_time
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from accounts.auth import IsOwner, acting_role, may
from accounts.models import User

from . import alerts, excel, listing, phones, secrets, work
from .ingest import Incoming, save_lead
from .models import ExportLink, Kind, Lead, Notification, Preferences, Source, Status

PAGE = 50
BOARD_COLUMN = 40
LINK_MINUTES = 15


class Leads(APIView):
    def get(self, request):
        role = acting_role(request)
        params = request.query_params
        page = max(1, int(params["page"])) if params.get("page", "").isdigit() else 1
        leads = listing.filtered(params, request.user, role)
        stats = listing.counts(leads)
        rows = listing.ordered(leads, params.get("sort"), params.get("queue", "all")).select_related("assigned_to")
        start = (page - 1) * PAGE
        answer = {
            "leads": [listing.lead_row(lead, role.may("numbers")) for lead in rows[start : start + PAGE]],
            "next_page": page + 1 if stats["shown"] > start + PAGE else None,
            "stats": stats,
        }
        if page == 1:
            by_source = listing.filtered(params, request.user, role, skip=("source",))
            answer["sources"] = dict(by_source.values_list("source").annotate(n=Count("id")).order_by())
            prefs = Preferences.load()
            answer["queues"] = {
                queue: listing.visible(request.user, role).filter(listing.queue_filter(queue, request.user, prefs)).count()
                for queue in ("action", "due", "mine", "unassigned")
            }
        return Response(answer)

    def post(self, request):
        """Add a lead by hand: a phone call or someone at the door."""
        role = _needs(request, "work")
        data = request.data
        name = str(data.get("name", "")).strip()
        if not name:
            raise ValidationError({"name": "Enter a name."})
        mobile = phones.normalise(data.get("mobile"))
        if not mobile:
            raise ValidationError({"mobile": "Enter a 10-digit mobile number."})
        if data.get("kind") not in Kind.values:
            raise ValidationError({"kind": "Pick hiring or service."})
        note = str(data.get("note", "")).strip()
        with transaction.atomic():
            lead, created = save_lead(
                Incoming(
                    source=Source.MANUAL, name=name, mobile=mobile, town=str(data.get("town", "")),
                    kind=data["kind"], actor=request.user,
                )
            )
            if note:
                work.note(lead, "note", note[:4000], request.user)
            seen = listing.visible(request.user, role).filter(pk=lead.pk).exists()
            if created and not seen:  # nobody adds a lead and then cannot open it
                work.set_person(lead, request.user.id, request.user)
                lead.save()
        if not created and not seen:
            raise ValidationError({"mobile": "This person is already a lead with someone else. Your enquiry was added there."})
        return Response({"lead": listing.lead_detail(lead, request.user, role), "created": created}, status=201)


class Board(APIView):
    """The same filters, one column per status."""

    def get(self, request):
        role = acting_role(request)
        params = request.query_params
        leads = listing.filtered(params, request.user, role, skip=("status",))
        stats = listing.counts(leads)
        columns = []
        for status in Status.values:
            rows = listing.ordered(leads.filter(status=status), params.get("sort")).select_related("assigned_to")
            columns.append(
                {"status": status, "count": stats[status], "leads": [listing.lead_row(l, role.may("numbers")) for l in rows[:BOARD_COLUMN]]}
            )
        return Response({"columns": columns, "stats": stats})


def _needs(request, right):
    role = acting_role(request)
    if not role.may(right):
        raise PermissionDenied("Your role does not allow this.")
    return role


def _lead(request, pk):
    """404 for a lead this person may not see, the same as for one that does not exist."""
    leads = listing.visible(request.user, acting_role(request))
    return get_object_or_404(leads.select_related("assigned_to", "campaign", "ad_set"), pk=pk)


def _shown(request, lead):
    return listing.lead_detail(lead, request.user, acting_role(request))


# Which right a change of each field needs.
RIGHTS = {
    "status": "work", "follow_up_at": "work", "assigned_to": "assign",
    "name": "edit", "mobile": "edit", "email": "edit", "town": "edit", "kind": "edit",
}


class LeadDetail(APIView):
    def get(self, request, pk):
        return Response(_shown(request, _lead(request, pk)))

    @transaction.atomic
    def patch(self, request, pk):
        get_object_or_404(Lead.objects.select_for_update(), pk=pk)
        lead, data, user = _lead(request, pk), request.data, request.user
        for right in {RIGHTS[name] for name in data if name in RIGHTS}:
            _needs(request, right)
        if "status" in data:
            work.set_status(lead, data["status"], user, str(data.get("reason", "")))
        if "assigned_to" in data:
            work.set_person(lead, data["assigned_to"], user)
        if "follow_up_at" in data:
            work.set_follow_up(lead, data["follow_up_at"], user)
        if {"name", "mobile", "email", "town", "kind"} & set(data):
            work.edit(lead, data, user)
        lead.save()
        return Response(_shown(request, lead))

    def delete(self, request, pk):
        _needs(request, "edit")
        lead = _lead(request, pk)
        # The delivery id stays, so the source cannot bring the lead back. The person's details go.
        lead.inboundevent_set.update(payload={}, error="The lead was deleted")
        lead.delete()
        return Response(status=204)


class Notes(APIView):
    def post(self, request, pk):
        _needs(request, "work")
        text = str(request.data.get("text", "")).strip()
        if not text:
            raise ValidationError({"text": "Write a note first."})
        lead = _lead(request, pk)
        work.note(lead, "note", text[:4000], request.user)
        lead.save(update_fields=["updated_at"])
        return Response(_shown(request, lead), status=201)


class Outcome(APIView):
    @transaction.atomic
    def post(self, request, pk):
        _needs(request, "work")
        get_object_or_404(Lead.objects.select_for_update(), pk=pk)
        lead = _lead(request, pk)
        work.record_outcome(lead, request.data.get("outcome"), request.data, request.user)
        lead.save()
        return Response(_shown(request, lead))


class Contact(APIView):
    """The number leaves the server here, one lead at a time, and each time is written in the history."""

    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "contact"

    def post(self, request, pk):
        lead = _lead(request, pk)
        if not acting_role(request).may("numbers"):
            _needs(request, "call")
            if lead.assigned_to_id != request.user.id:
                raise PermissionDenied("You can call leads that are assigned to you.")
        return Response({"url": work.contact_link(lead, request.data.get("channel"), request.user)})


class Bulk(APIView):
    @transaction.atomic
    def post(self, request):
        for right in {RIGHTS[name] for name in ("status", "assigned_to") if name in request.data}:
            _needs(request, right)
        ids = [i for i in request.data.get("ids", []) if isinstance(i, int)][:500]
        leads = list(listing.visible(request.user, acting_role(request)).select_for_update().filter(pk__in=ids))
        people = {u.id: u for u in User.objects.all()}
        for lead in leads:
            if lead.assigned_to_id:
                lead.assigned_to = people[lead.assigned_to_id]
            if "status" in request.data:
                work.set_status(lead, request.data["status"], request.user)
            if "assigned_to" in request.data:
                work.set_person(lead, request.data["assigned_to"], request.user)
            lead.save()
        return Response({"changed": len(leads)})


# Excel ---------------------------------------------------------------------------------------------------------------


def _export_request(request):
    columns = [c for c in request.data.get("columns", []) if c in excel.COLUMNS]
    if not columns:
        raise ValidationError({"columns": "Pick at least one column."})
    params = {k: str(request.data.get(k) or "") for k in ("from", "to", "source", "status", "kind")} | {"days": "all"}
    leads = listing.filtered(params, request.user, acting_role(request)).select_related("assigned_to")
    return leads, columns


class ExportPreview(APIView):
    permission_classes = [may("export")]

    def post(self, request):
        leads, columns = _export_request(request)
        return Response(
            {
                "count": leads.count(),
                "headings": [excel.COLUMNS[c][0] for c in columns],
                "rows": [excel.row(lead, columns, acting_role(request).may("numbers")) for lead in leads[:5]],
            }
        )


class Exports(APIView):
    permission_classes = [may("export")]

    def get(self, request):
        links = ExportLink.objects.filter(created_by=request.user)[:5]
        return Response(
            [
                {"id": l.id, "rows": len(l.lead_ids), "created_at": l.created_at, "expires_at": l.expires_at, "used_at": l.used_at}
                for l in links
            ]
        )

    def post(self, request):
        leads, columns = _export_request(request)
        ids = list(leads.values_list("id", flat=True))
        if not ids:
            raise ValidationError({"detail": "No leads match. Change the dates or filters."})
        token = random.token_urlsafe(32)
        link = ExportLink.objects.create(
            token_hash=secrets.token_hash(token), created_by=request.user, lead_ids=ids, columns=columns,
            expires_at=timezone.now() + timedelta(minutes=LINK_MINUTES), full=acting_role(request).may("numbers"),
        )
        return Response({"id": link.id, "token": token, "rows": len(ids), "expires_at": link.expires_at}, status=201)


class Redeem(APIView):
    """Opens a link once. It is a POST, so a chat app that previews the link cannot use it up."""

    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "redeem"

    def post(self, request):
        now = timezone.now()
        links = ExportLink.objects.filter(token_hash=secrets.token_hash(str(request.data.get("token", ""))))
        if not links.filter(used_at=None, expires_at__gt=now).update(used_at=now):
            raise ValidationError({"detail": "This link was already used or has ended. Make a new Excel file."})
        link = links.get()
        leads = Lead.objects.filter(pk__in=link.lead_ids).select_related("assigned_to")
        response = HttpResponse(
            excel.workbook(leads, link.columns, link.full),
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        response["Content-Disposition"] = f'attachment; filename="leads-{timezone.localdate():%Y-%m-%d}.xlsx"'
        response["Cache-Control"] = "no-store"
        return response


# Alerts and rules ----------------------------------------------------------------------------------------------------


class Pulse(APIView):
    """A small answer the app asks for every few seconds. When 'stamp' changes, the app reloads its lists."""

    def get(self, request):
        from ads.models import ChangeRequest

        role = acting_role(request)
        leads = listing.visible(request.user, role)
        mine = Notification.objects.filter(user=request.user)
        return Response(
            {
                "new": leads.filter(status=Status.NEW).count(),
                "unread": mine.filter(read_at=None).count(),
                "latest": mine.aggregate(m=Max("id"))["m"] or 0,
                "stamp": f"{leads.aggregate(m=Max('updated_at'))['m']}/{leads.count()}",
                "changes": ChangeRequest.objects.filter(status="pending").count() if role.is_owner else 0,
                # Changes when the owner edits this role or gives the person another one. The app then reloads the menu.
                "access": f"{role.pk}/{role.changed_at.timestamp()}",
                "sample": Lead.objects.filter(is_sample=True).exists(),
            }
        )


class Notifications(APIView):
    def get(self, request):
        items = Notification.objects.filter(user=request.user)[:40]
        return Response(
            [
                {"id": n.id, "kind": n.kind, "text": n.text, "lead": n.lead_id, "at": n.created_at, "unread": n.read_at is None}
                for n in items
            ]
        )

    def post(self, request):
        Notification.objects.filter(user=request.user, read_at=None).update(read_at=timezone.now())
        return Response(status=204)


def preferences(prefs):
    return {
        "notify_new": prefs.notify_new,
        "chat_webhook": secrets.hint(secrets.unseal(prefs.chat_webhook, "")),
        "reminder_hours": prefs.reminder_hours,
        "daily_summary": prefs.daily_summary,
        "daily_summary_time": f"{prefs.daily_summary_time:%H:%M}",
        "assign_hiring": prefs.assign_hiring,
        "assign_service": prefs.assign_service,
        "hiring_words": prefs.hiring_words,
        "wa_hiring": prefs.wa_hiring,
        "wa_service": prefs.wa_service,
    }


class Rules(APIView):
    permission_classes = [may("connections")]

    def get(self, request):
        return Response(preferences(Preferences.load()))

    def patch(self, request):
        prefs, data = Preferences.load(), request.data
        for name in ("notify_new", "daily_summary"):
            if name in data:
                setattr(prefs, name, bool(data[name]))
        for name in ("hiring_words", "wa_hiring", "wa_service"):
            if name in data:
                setattr(prefs, name, str(data[name]).strip()[:500])
        if "reminder_hours" in data:
            if data["reminder_hours"] not in (0, 1, 2, 4, 8, 24):
                raise ValidationError({"reminder_hours": "Pick a time from the list."})
            prefs.reminder_hours = data["reminder_hours"]
        if "daily_summary_time" in data:
            try:
                chosen = parse_time(str(data["daily_summary_time"]))
            except ValueError:
                chosen = None
            if not chosen:
                raise ValidationError({"daily_summary_time": "Use a time like 20:30."})
            prefs.daily_summary_time = chosen
            # A later time today should still get today's summary.
            if timezone.localtime().time() < chosen:
                prefs.last_summary_on = None
        for name in ("assign_hiring", "assign_service"):
            if name in data:
                rule = str(data[name] or "")
                if rule not in ("", "share") and not User.objects.filter(pk=rule if rule.isdigit() else 0, is_active=True).exists():
                    raise ValidationError({name: "Pick a person from the list."})
                setattr(prefs, name, rule)
        if "chat_webhook" in data:
            url = str(data["chat_webhook"] or "").strip()
            if url and not alerts.chat_address_ok(url):
                raise ValidationError({"chat_webhook": "Paste a Slack or Google Chat webhook address (https://…)."})
            if url:
                error = alerts.post_to_chat(url, "Leads platform is connected. New lead alerts will come here.")
                if error:
                    raise ValidationError({"chat_webhook": error})
            prefs.chat_webhook = secrets.seal(url) if url else ""
        prefs.save()
        return Response(preferences(prefs))


class SampleData(APIView):
    permission_classes = [IsOwner]

    @transaction.atomic
    def delete(self, request):
        from ads.models import Campaign, ChangeRequest

        ChangeRequest.objects.filter(is_sample=True).delete()
        Lead.objects.filter(is_sample=True).delete()
        Campaign.objects.filter(is_sample=True).delete()
        return Response(status=204)
