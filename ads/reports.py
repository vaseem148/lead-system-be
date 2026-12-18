"""Numbers for the Campaigns page, Claude and the daily summary."""
from collections import defaultdict
from datetime import timedelta

from django.db.models import Count, Q, Sum
from django.utils import timezone

from leads.listing import since
from leads.models import Lead, Source, Status

from .models import AdSet, Campaign, DailyStat


def per_lead(spend, leads):
    return round(float(spend) / leads, 2) if leads else None


def _totals(first, last):
    found = DailyStat.objects.filter(date__gte=first, date__lte=last).aggregate(spend=Sum("spend"), leads=Sum("leads"), clicks=Sum("clicks"))
    spend, leads = float(found["spend"] or 0), found["leads"] or 0
    return {"spend": spend, "leads": leads, "clicks": found["clicks"] or 0, "cost_per_lead": per_lead(spend, leads)}


def campaign_report(days):
    today = timezone.localdate()
    first = today - timedelta(days=days - 1)
    stats = {
        row["ad_set"]: row
        for row in DailyStat.objects.filter(date__gte=first).values("ad_set").annotate(
            spend=Sum("spend"), leads=Sum("leads"), clicks=Sum("clicks"), impressions=Sum("impressions")
        )
    }
    recent = Lead.objects.filter(received_at__gte=since(days))
    won = Count("id", filter=Q(status=Status.WON))
    won_by_ad_set = dict(recent.exclude(ad_set=None).values_list("ad_set").annotate(n=won).order_by())
    won_by_campaign = dict(recent.exclude(campaign=None).values_list("campaign").annotate(n=won).order_by())

    sets = defaultdict(list)
    for ad_set in AdSet.objects.select_related("campaign"):
        found = stats.get(ad_set.id, {})
        spend, leads = float(found.get("spend") or 0), found.get("leads") or 0
        sets[ad_set.campaign_id].append(
            {
                "id": ad_set.id, "name": ad_set.name, "status": ad_set.status, "spend": spend, "leads": leads,
                "clicks": found.get("clicks") or 0, "impressions": found.get("impressions") or 0,
                "cost_per_lead": per_lead(spend, leads), "won": won_by_ad_set.get(ad_set.id, 0),
            }
        )

    campaigns = []
    for campaign in Campaign.objects.all():
        own = sorted(sets[campaign.id], key=lambda s: -s["spend"])
        spend, leads = sum(s["spend"] for s in own), sum(s["leads"] for s in own)
        wins = won_by_campaign.get(campaign.id, 0)
        campaigns.append(
            {
                "id": campaign.id, "name": campaign.name, "platform": campaign.platform, "status": campaign.status,
                "spend": spend, "leads": leads, "clicks": sum(s["clicks"] for s in own),
                "impressions": sum(s["impressions"] for s in own), "cost_per_lead": per_lead(spend, leads),
                "won": wins, "cost_per_won": per_lead(spend, wins), "ad_sets": own,
            }
        )
    campaigns.sort(key=lambda c: (-c["spend"], c["name"]))

    per_day = dict(DailyStat.objects.filter(date__gte=first).values_list("date").annotate(n=Sum("leads")).order_by())
    labels = dict(Source.choices)
    sources = recent.values("source").annotate(leads=Count("id"), won=won).order_by("-leads")
    return {
        "days": days,
        "totals": _totals(first, today)
        | {"active": sum(c["status"] == "active" for c in campaigns), "won": sum(c["won"] for c in campaigns)},
        "before": _totals(first - timedelta(days=days), first - timedelta(days=1)),
        "campaigns": campaigns,
        "by_source": [{"source": s["source"], "label": labels[s["source"]], "leads": s["leads"], "won": s["won"]} for s in sources],
        "by_day": [
            {"date": day, "leads": per_day.get(day, 0)} for day in (first + timedelta(days=n) for n in range(days))
        ],
        "first_call_minutes": first_call_minutes(recent),
    }


def first_call_minutes(leads):
    """The middle waiting time from enquiry to first call. Half of the leads were called faster than this."""
    waits = sorted(
        (called - arrived).total_seconds() / 60
        for arrived, called in leads.exclude(first_contact_at=None).values_list("first_received_at", "first_contact_at")
        if called >= arrived
    )
    return round(waits[len(waits) // 2]) if waits else None


def lead_report(days, kind=""):
    leads = Lead.objects.filter(received_at__gte=since(days))
    if kind:
        leads = leads.filter(kind=kind)
    count = Count("id")

    def split(field):
        return {name or "not given": n for name, n in leads.values_list(field).annotate(n=count).order_by("-n")[:12]}

    return {
        "from": str(timezone.localtime(since(days)).date()),
        "to": str(timezone.localdate()),
        "total": leads.count(),
        "by_status": split("status"),
        "by_source": split("source"),
        "by_type": split("kind"),
        "by_town": split("town"),
        "first_call_minutes": first_call_minutes(leads),
    }
