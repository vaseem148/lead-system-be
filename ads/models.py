from django.conf import settings
from django.db import models
from django.utils import timezone


class Campaign(models.Model):
    PLATFORMS = [("meta", "Meta"), ("google", "Google Ads")]
    STATUSES = [("active", "Active"), ("paused", "Paused"), ("off", "Off")]

    platform = models.CharField(max_length=10, choices=PLATFORMS)
    external_id = models.CharField(max_length=40)
    name = models.CharField(max_length=200)
    status = models.CharField(max_length=10, choices=STATUSES, default="active")
    is_sample = models.BooleanField(default=False)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["platform", "external_id"], name="one_campaign_per_id")]

    def __str__(self):
        return self.name


class AdSet(models.Model):
    """A Meta ad set or a Google ad group."""

    campaign = models.ForeignKey(Campaign, on_delete=models.CASCADE, related_name="ad_sets")
    external_id = models.CharField(max_length=40)
    name = models.CharField(max_length=200)
    status = models.CharField(max_length=10, choices=Campaign.STATUSES, default="active")

    class Meta:
        constraints = [models.UniqueConstraint(fields=["campaign", "external_id"], name="one_ad_set_per_id")]

    def __str__(self):
        return self.name


class DailyStat(models.Model):
    """What the ad platform reports for one ad set on one day."""

    ad_set = models.ForeignKey(AdSet, on_delete=models.CASCADE, related_name="stats")
    date = models.DateField(db_index=True)
    spend = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    impressions = models.PositiveIntegerField(default=0)
    clicks = models.PositiveIntegerField(default=0)
    leads = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["ad_set", "date"], name="one_stat_per_day")]


class ChangeRequest(models.Model):
    """A change that waits for the owner's yes. Claude and the Campaigns page both write here, never straight to the ads."""

    kind = models.CharField(max_length=20)  # campaign_status ad_set_status lead_status lead_assign
    campaign = models.ForeignKey(Campaign, null=True, blank=True, on_delete=models.CASCADE)
    ad_set = models.ForeignKey(AdSet, null=True, blank=True, on_delete=models.CASCADE)
    lead = models.ForeignKey("leads.Lead", null=True, blank=True, on_delete=models.CASCADE)
    old_value = models.CharField(max_length=40, blank=True)
    new_value = models.CharField(max_length=40, blank=True)
    summary = models.CharField(max_length=300)
    reason = models.CharField(max_length=500, blank=True)
    asked_by = models.CharField(max_length=80)
    status = models.CharField(max_length=10, default="pending")  # pending done rejected failed
    error = models.CharField(max_length=300, blank=True)
    decided_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    decided_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    is_sample = models.BooleanField(default=False)

    class Meta:
        ordering = ["-created_at", "-id"]
