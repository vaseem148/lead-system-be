from datetime import time

from django.conf import settings
from django.db import models
from django.utils import timezone


class Source(models.TextChoices):
    FACEBOOK_FORM = "facebook_form", "Facebook form"
    INSTAGRAM_FORM = "instagram_form", "Instagram form"
    WHATSAPP = "whatsapp", "WhatsApp"
    MESSENGER = "messenger", "Messenger"
    INSTAGRAM_DM = "instagram_dm", "Instagram DM"
    WEBSITE = "website", "Website"
    GOOGLE_ADS = "google_ads", "Google Ads form"
    INDIAMART = "indiamart", "IndiaMART"
    MANUAL = "manual", "Phone or walk-in"


CHAT_SOURCES = {Source.WHATSAPP, Source.MESSENGER, Source.INSTAGRAM_DM}


class Status(models.TextChoices):
    NEW = "new", "New"
    CALLED = "called", "Called"
    INTERESTED = "interested", "Interested"
    WON = "won", "Hired or won"
    LOST = "lost", "Not interested"


OPEN_STATUSES = [Status.NEW, Status.CALLED, Status.INTERESTED]


class Kind(models.TextChoices):
    HIRING = "hiring", "Hiring"
    SERVICE = "service", "Service"


class Lead(models.Model):
    name = models.CharField(max_length=120)
    mobile = models.CharField(max_length=20, blank=True, db_index=True, help_text="Like +919000010000")
    email = models.CharField(max_length=160, blank=True)
    town = models.CharField(max_length=80, blank=True)
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.SERVICE)
    source = models.CharField(max_length=20, choices=Source.choices)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.NEW)
    ad_or_form = models.CharField(max_length=200, blank=True)
    campaign = models.ForeignKey("ads.Campaign", null=True, blank=True, on_delete=models.SET_NULL, related_name="crm_leads")
    ad_set = models.ForeignKey("ads.AdSet", null=True, blank=True, on_delete=models.SET_NULL, related_name="crm_leads")
    answers = models.JSONField(default=list, blank=True, help_text='[{"q": "Two-wheeler", "a": "Yes"}]')
    contact_ref = models.CharField(max_length=80, blank=True, db_index=True, help_text="Chat sender id (Messenger, Instagram)")

    assigned_to = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="leads")
    follow_up_at = models.DateTimeField(null=True, blank=True, db_index=True)
    lost_reason = models.CharField(max_length=120, blank=True)

    enquiries = models.PositiveIntegerField(default=1)
    first_received_at = models.DateTimeField(default=timezone.now)
    received_at = models.DateTimeField(default=timezone.now, db_index=True, help_text="The latest enquiry")
    first_contact_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    reminded_at = models.DateTimeField(null=True, blank=True)
    follow_up_notified_at = models.DateTimeField(null=True, blank=True)

    is_sample = models.BooleanField(default=False)
    updated_at = models.DateTimeField(auto_now=True, db_index=True)

    class Meta:
        ordering = ["-received_at", "-id"]
        indexes = [models.Index(fields=["status", "-received_at"])]

    def __str__(self):
        return self.name


class Activity(models.Model):
    """One line of a lead's history."""

    lead = models.ForeignKey(Lead, on_delete=models.CASCADE, related_name="activities")
    kind = models.CharField(max_length=12)  # arrived repeat message status assign note call whatsapp follow_up edit
    text = models.TextField()
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at", "-id"]


class Preferences(models.Model):
    """Alerts and work rules. One row."""

    notify_new = models.BooleanField(default=True)
    chat_webhook = models.TextField(blank=True, help_text="Encrypted Slack or Google Chat webhook address")
    reminder_hours = models.PositiveIntegerField(default=4, help_text="0 = off")
    daily_summary = models.BooleanField(default=True)
    daily_summary_time = models.TimeField(default=time(20, 30))
    last_summary_on = models.DateField(null=True, blank=True)
    # "" = nobody, "share" = the person with the fewest open leads, from the roles that get new leads, or a user id
    assign_hiring = models.CharField(max_length=12, blank=True, default="share")
    assign_service = models.CharField(max_length=12, blank=True, default="share")
    hiring_words = models.TextField(default="hiring, job, vacancy, career, interview, applicant, recruit, resume, walk-in, velai")
    wa_hiring = models.TextField(default="Hi {name}, thank you for applying. When can we call you about the job?")
    wa_service = models.TextField(default="Hi {name}, thank you for your enquiry. When can we call you about the service?")

    @classmethod
    def load(cls):
        return cls.objects.get_or_create(pk=1)[0]


class Notification(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="notifications")
    kind = models.CharField(max_length=12)  # new_lead reminder follow_up summary change problem
    text = models.CharField(max_length=300)
    lead = models.ForeignKey(Lead, null=True, blank=True, on_delete=models.CASCADE)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]


class ChatMessage(models.Model):
    """Messages waiting to go to the team chat. The worker sends them, so a slow chat never delays a lead."""

    text = models.TextField()
    created_at = models.DateTimeField(default=timezone.now)
    sent_at = models.DateTimeField(null=True, blank=True)
    tries = models.PositiveIntegerField(default=0)
    next_try_at = models.DateTimeField(default=timezone.now)
    error = models.CharField(max_length=200, blank=True)


class ExportLink(models.Model):
    """A one-time Excel link. Only a hash of the link is stored, and the file is made when it is downloaded."""

    token_hash = models.CharField(max_length=64, unique=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    lead_ids = models.JSONField()
    columns = models.JSONField()
    created_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField()
    full = models.BooleanField(default=True, help_text="False = numbers hidden, as its maker sees them")
    used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
