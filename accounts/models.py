from django.contrib.auth.models import AbstractUser
from django.db import models

# What a role may do. The owner ticks these in the app. 'needs': a right that makes no sense without another one.
# Not in this list on purpose, because only an owner may do it: people, roles, Claude keys and Claude's change requests.
PERMISSIONS = [
    {"key": "numbers", "group": "Leads", "label": "See full mobile numbers", "help": "Without this, numbers and emails are hidden"},
    {"key": "call", "group": "Leads", "label": "Call and WhatsApp their own leads", "help": "The number stays hidden in the list. Each call is written in the history"},
    {"key": "work", "group": "Leads", "label": "Change status, follow-up and notes", "help": "Also adds new leads by hand"},
    {"key": "assign", "group": "Leads", "label": "Give leads to other people", "help": ""},
    {"key": "share", "group": "Leads", "label": "Gets new leads by turn", "help": "Used when new leads are shared between the team"},
    {"key": "edit", "group": "Leads", "label": "Edit details and delete leads", "help": "", "needs": "numbers"},
    {"key": "export", "group": "Other pages", "label": "Download Excel", "help": "Numbers are hidden in the file too, if this role cannot see them"},
    {"key": "campaigns", "group": "Other pages", "label": "See campaigns and ad costs", "help": ""},
    {"key": "ads", "group": "Other pages", "label": "Pause and turn on ads", "help": "", "needs": "campaigns"},
    {"key": "connections", "group": "Other pages", "label": "Set up connections and alerts", "help": "Meta, WhatsApp, website, reminders and who gets new leads"},
]
KEYS = [p["key"] for p in PERMISSIONS]


class Role(models.Model):
    """What a group of people sees and does. The Owner role is fixed and may do everything."""

    class Sees(models.TextChoices):
        ALL = "all", "All leads"
        HIRING = "hiring", "Hiring leads"
        SERVICE = "service", "Service leads"
        OWN = "own", "Only their own leads"

    name = models.CharField(max_length=40, unique=True)
    is_owner = models.BooleanField(default=False)
    can = models.JSONField(default=list, blank=True)
    # Whatever is chosen here, people always see the leads they follow up.
    sees = models.CharField(max_length=8, choices=Sees.choices, default=Sees.ALL)
    changed_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-is_owner", "name"]

    def __str__(self):
        return self.name

    def may(self, key):
        return self.is_owner or key in self.can

    @property
    def rights(self):
        # New leads are never shared out to an owner.
        return [key for key in KEYS if self.may(key) and not (self.is_owner and key == "share")]


class User(AbstractUser):
    first_name = last_name = None
    name = models.CharField(max_length=80)
    role = models.ForeignKey(Role, on_delete=models.PROTECT, related_name="people")

    def __str__(self):
        return self.name or self.username
