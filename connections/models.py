import secrets as random

from django.conf import settings
from django.db import models
from django.utils import timezone

from leads import secrets


def new_key():
    return random.token_urlsafe(24)


class Connection(models.Model):
    """One card on the Connections page. What each card needs is described in catalog.py."""

    key = models.CharField(max_length=20, unique=True)
    enabled = models.BooleanField(default=False)
    config = models.JSONField(default=dict, blank=True)
    sealed = models.TextField(blank=True, help_text="Encrypted secrets")
    hook_key = models.CharField(max_length=40, default=new_key, help_text="Part of our webhook address, or the key the sender must send")
    last_event_at = models.DateTimeField(null=True, blank=True)
    last_ok_at = models.DateTimeField(null=True, blank=True, help_text="Last successful test or sync")
    last_error = models.CharField(max_length=300, blank=True)
    last_error_at = models.DateTimeField(null=True, blank=True)

    @classmethod
    def get(cls, key):
        return cls.objects.get_or_create(key=key)[0]

    @property
    def secrets(self):
        return secrets.unseal(self.sealed, {})

    def set_secret(self, name, value):
        self.sealed = secrets.seal({**self.secrets, name: value})

    def ok(self):
        Connection.objects.filter(pk=self.pk).update(last_ok_at=timezone.now(), last_error="", last_error_at=None)

    def failed(self, error):
        Connection.objects.filter(pk=self.pk).update(last_error=str(error)[:300], last_error_at=timezone.now())


class InboundEvent(models.Model):
    """Every delivery from outside, kept as it came. It stops double deliveries and lets a failed one run again."""

    source = models.CharField(max_length=20, help_text="Connection key")
    external_id = models.CharField(max_length=120)
    payload = models.JSONField()
    status = models.CharField(max_length=10, default="pending")  # pending done ignored spam failed
    error = models.CharField(max_length=300, blank=True)
    tries = models.PositiveIntegerField(default=0)
    next_try_at = models.DateTimeField(default=timezone.now)
    lead = models.ForeignKey("leads.Lead", null=True, blank=True, on_delete=models.SET_NULL)
    received_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-received_at", "-id"]
        constraints = [models.UniqueConstraint(fields=["source", "external_id"], name="each_delivery_once")]


class ClaudeKey(models.Model):
    """Lets Claude read masked leads and suggest changes. Only a hash is stored."""

    name = models.CharField(max_length=60)
    key_hash = models.CharField(max_length=64, unique=True)
    ending = models.CharField(max_length=6)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    created_at = models.DateTimeField(default=timezone.now)
    last_used_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
