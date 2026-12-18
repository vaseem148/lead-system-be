from rest_framework.exceptions import NotFound
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.auth import IsOwner, may

from . import changes, reports
from .models import ChangeRequest


class Report(APIView):
    permission_classes = [may("campaigns")]

    def get(self, request):
        days = {"7": 7, "30": 30, "90": 90}.get(request.query_params.get("days"), 7)
        return Response(reports.campaign_report(days))


def shown(change):
    return {
        "id": change.id, "summary": change.summary, "reason": change.reason, "asked_by": change.asked_by,
        "status": change.status, "error": change.error, "created_at": change.created_at, "decided_at": change.decided_at,
        "decided_by": change.decided_by.name if change.decided_by else "",
    }


class Changes(APIView):
    permission_classes = [IsOwner]

    def get(self, request):
        rows = ChangeRequest.objects.select_related("decided_by")
        return Response(
            {
                "pending": [shown(c) for c in rows.filter(status="pending")],
                "decided": [shown(c) for c in rows.exclude(status="pending").order_by("-decided_at")[:5]],
            }
        )


class Decide(APIView):
    permission_classes = [IsOwner]

    def post(self, request, pk):
        return Response(shown(changes.decide(pk, request.data.get("yes") is True, request.user)))


class AdStatus(APIView):
    """The button on the Campaigns page. The app asks 'are you sure' first, so this runs at once."""

    permission_classes = [may("ads")]

    def post(self, request):
        target = changes.find_target(request.data.get("campaign"), request.data.get("ad_set"))
        if not any(target.values()):
            raise NotFound("This campaign is not here any more.")
        change = changes.propose_ad_change(**target, status=request.data.get("status"), asked_by=request.user.name)
        return Response(shown(changes.decide(change.id, True, request.user)))
