"""Sample people, leads and ad numbers, so every screen has something to show. The numbers agree with each other:
each ad lead in the inbox is also counted in its ad set."""
import random
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from accounts.models import Role, User
from ads.models import AdSet, Campaign, ChangeRequest, DailyStat
from leads.models import Activity, Kind, Lead, Preferences, Source, Status
from leads.work import nice_time

TOWNS = [
    "Chennai", "Tiruvallur", "Tiruttani", "Tambaram", "Kanchipuram", "Arakkonam", "Avadi", "Chengalpattu", "Sriperumbudur",
    "Oragadam", "Ponneri", "Guduvanchery", "Maraimalai Nagar", "Poonamallee",
]
CAMPAIGNS = [
    # platform, name, status, kind, [(ad set, cost per lead, leads per day, status)]
    ("meta", "Field engineer hiring test", "active", Kind.HIRING, [("Poster towns", 26, 3.4, "active"), ("Rest of state", 33, 2.6, "active")]),
    ("meta", "Laptop service at home", "paused", Kind.SERVICE, [("Service at home", 52, 1.5, "paused")]),
    ("google", "Laptop repair near me", "active", Kind.SERVICE, [("Repair near me", 57, 1.7, "active")]),
    ("meta", "Website visitors return", "off", Kind.SERVICE, [("All visitors", 0, 0, "off")]),
]
HIRING = {
    "Field experience": ["2 years laptop repair", "Fresher", "1 year printer service", "3 years desktop support", "6 months mobile repair"],
    "Two-wheeler": ["Yes", "Yes", "Yes", "No"],
    "Qualification": ["ITI electronics", "Diploma ECE", "BE Computer Science", "BSc Computer Science", "12th pass"],
    "Can join": ["Immediately", "In 15 days", "After one month"],
}
SERVICE = {
    "Problem": ["Not turning on", "Screen broken", "Very slow", "Keyboard not working", "Battery drains fast", "Overheating"],
    "Laptop brand": ["HP", "Dell", "Lenovo", "Acer", "Asus"],
    "Best time to call": ["Morning", "Afternoon", "After 6 PM"],
}
CHATS = ["Hi, is the laptop service available at home?", "How much for a screen change?", "Is the engineer job still open?", "Please call me after 6 PM"]
LOST = ["Salary too low", "Too far", "Already repaired", "Price too high", "Did not want travel"]
NOTES = ["Prefers a call in the evening", "Asked for the salary range", "Will send the laptop photo on WhatsApp", "Has own tool kit"]


class Command(BaseCommand):
    help = "Fill the database with sample data (development only)."

    def add_arguments(self, parser):
        parser.add_argument("--force", action="store_true", help="Also run when DJANGO_DEBUG=0")

    @transaction.atomic
    def handle(self, force=False, **options):
        if not settings.DEBUG and not force:
            raise CommandError("Sample sign-ins have known passwords. This only runs with DJANGO_DEBUG=1.")
        self.random = random.Random(7)
        self.number = 0
        Lead.objects.filter(is_sample=True).delete()
        Campaign.objects.filter(is_sample=True).delete()
        self.owner = self.person("owner", "Owner", Role.objects.get(is_owner=True))
        manager = Role.objects.filter(name="Manager").first() or Role.objects.create(name="Manager", can=["call", "work", "assign", "share"])
        self.managers = [self.person("manager", "Office manager", manager), self.person("service", "Service desk", manager)]
        Preferences.load()
        self.now = timezone.now().replace(second=0, microsecond=0)
        self.ads()
        self.others()
        self.first_row()
        self.question()
        self.stdout.write(self.style.SUCCESS(f"{Lead.objects.filter(is_sample=True).count()} sample leads are ready."))
        self.stdout.write("Sign in as owner / leads-demo-1 or manager / leads-demo-1")

    def person(self, username, name, role):
        user, created = User.objects.get_or_create(username=username, defaults={"name": name, "role": role})
        if created:
            user.set_password("leads-demo-1")
            user.save()
        return user

    def ads(self):
        today = timezone.localdate()
        for number, (platform, name, status, kind, ad_sets) in enumerate(CAMPAIGNS, start=1):
            campaign = Campaign.objects.create(platform=platform, external_id=f"sample-{number}", name=name, status=status, is_sample=True)
            for position, (set_name, cost, per_day, set_status) in enumerate(ad_sets, start=1):
                ad_set = AdSet.objects.create(campaign=campaign, external_id=f"sample-{number}-{position}", name=set_name, status=set_status)
                for back in range(59 if per_day else -1, -1, -1):
                    weekday = (today - timedelta(days=back)).weekday()
                    amount = per_day * (1.25 if weekday in (5, 6) else 0.92) * self.random.uniform(0.55, 1.45)
                    leads = int(amount + self.random.random())
                    if back == 0:
                        leads = min(leads, 2)
                    spend = Decimal(max(leads, 1) * cost * self.random.uniform(0.86, 1.14)).quantize(Decimal("1"))
                    DailyStat.objects.create(
                        ad_set=ad_set, date=today - timedelta(days=back), spend=spend, leads=leads,
                        clicks=int(leads * self.random.uniform(5.5, 9)) + 3, impressions=int(leads * 310) + 240,
                    )
                    for _ in range(leads):
                        source = Source.GOOGLE_ADS if platform == "google" else self.random.choice([Source.FACEBOOK_FORM] * 3 + [Source.INSTAGRAM_FORM] * 2)
                        self.lead(source, kind, back, campaign=campaign, ad_set=ad_set, form=f"{name}, {set_name.lower()}")

    @staticmethod
    def cost(ad_set):
        week = ad_set.stats.filter(date__gt=timezone.localdate() - timedelta(days=7)).aggregate(spend=Sum("spend"), leads=Sum("leads"))
        return round(week["spend"] / max(week["leads"], 1))

    def others(self):
        for back in range(45):
            for source, chance in ((Source.WHATSAPP, 0.6), (Source.WEBSITE, 0.5), (Source.MESSENGER, 0.22), (Source.INSTAGRAM_DM, 0.2), (Source.INDIAMART, 0.15), (Source.MANUAL, 0.2)):
                if self.random.random() < chance:
                    kind = Kind.SERVICE if source == Source.INDIAMART else self.random.choice([Kind.HIRING, Kind.SERVICE])
                    self.lead(source, kind, back, form={"website": "Contact form", "indiamart": "Buy lead"}.get(source, ""))

    def lead(self, source, kind, back, *, campaign=None, ad_set=None, form="", arrived=None, status=None):
        self.number += 1
        pick = self.random
        if arrived is None:
            arrived = self.now - timedelta(days=back, minutes=pick.randint(4, 600) if back == 0 else pick.randint(-500, 500))
            arrived = min(arrived, self.now - timedelta(minutes=4))
        age = (self.now - arrived).total_seconds() / 3600
        if status is None:
            if age < 8:
                weights = [75, 20, 5, 0, 0]
            elif age < 48:
                weights = [16, 46, 24, 3, 11]
            else:
                weights = [1, 20, 22, 17, 40]
            status = pick.choices(Status.values, weights)[0]
        chat = source in (Source.WHATSAPP, Source.MESSENGER, Source.INSTAGRAM_DM)
        questions = {} if chat or source == Source.MANUAL else (HIRING if kind == Kind.HIRING else SERVICE)
        person = pick.choice(self.managers) if pick.random() < 0.88 else None
        is_open = status in (Status.NEW, Status.CALLED, Status.INTERESTED)
        called = None if status == Status.NEW else min(arrived + timedelta(minutes=pick.choice([6, 14, 25, 48, 95, 180, 420])), self.now)
        follow = None
        if status in (Status.CALLED, Status.INTERESTED) and pick.random() < (0.75 if age < 24 * 7 else 0.12):
            follow = self.now + timedelta(hours=pick.choice([-3, -1, 2, 4, 20, 26, 47, 70]))
        lead = Lead.objects.create(
            name=f"Applicant {self.number}" if kind == Kind.HIRING else f"Customer {self.number}",
            # 90000 1xxxx: sample numbers, the same block as in the design
            mobile="" if source in (Source.MESSENGER, Source.INSTAGRAM_DM) and pick.random() < 0.6 else f"+9190000{10000 + self.number * 37 % 89999:05d}",
            email=f"sample{self.number}@example.com" if source == Source.WEBSITE else "",
            town=pick.choice(TOWNS), kind=kind, source=source, status=status, ad_or_form=form, campaign=campaign, ad_set=ad_set,
            answers=[{"q": q, "a": pick.choice(a)} for q, a in questions.items()], assigned_to=person, follow_up_at=follow,
            lost_reason=pick.choice(LOST) if status == Status.LOST else "", received_at=arrived, first_received_at=arrived,
            first_contact_at=called, closed_at=None if is_open else called + timedelta(hours=1), is_sample=True,
        )
        self.history(lead, chat)
        return lead

    def history(self, lead, chat):
        label, rows = lead.get_source_display(), []

        def add(kind, text, at, actor=None):
            rows.append(Activity(lead=lead, kind=kind, text=text, created_at=min(at, self.now), actor=actor))

        add("arrived", "Added by hand" if lead.source == Source.MANUAL else f"Arrived from {label}", lead.received_at)
        if chat:
            add("message", self.random.choice(CHATS), lead.received_at + timedelta(seconds=5))
        if lead.assigned_to:
            add("assign", f"Follow-up by {lead.assigned_to.name}", lead.received_at + timedelta(seconds=10))
        if lead.first_contact_at:
            who, at = lead.assigned_to or self.owner, lead.first_contact_at
            add("call", "Opened the number to call", at, who)
            results = {"called": "No answer", "interested": "Spoke: interested", "won": "Spoke: hired or won", "lost": "Spoke: not interested"}
            add("call", results[lead.status], at + timedelta(minutes=3), who)
            reason = f": {lead.lost_reason}" if lead.lost_reason else ""
            add("status", f"New → {lead.get_status_display()}{reason}", at + timedelta(minutes=3, seconds=1), who)
            if lead.follow_up_at:
                add("follow_up", f"Follow up on {nice_time(lead.follow_up_at)}", at + timedelta(minutes=4), who)
            if self.random.random() < 0.3:
                add("note", self.random.choice(NOTES), at + timedelta(minutes=5), who)
        Activity.objects.bulk_create(rows)

    def first_row(self):
        """A fresh hiring lead on top, like in the design, and a person who enquired twice."""
        campaign = Campaign.objects.get(external_id="sample-1")
        ad_set = campaign.ad_sets.get(external_id="sample-1-1")
        lead = self.lead(
            Source.FACEBOOK_FORM, Kind.HIRING, 0, campaign=campaign, ad_set=ad_set, arrived=self.now - timedelta(minutes=1),
            status=Status.NEW, form="Field engineer hiring test, poster towns",
        )
        again = self.now - timedelta(minutes=26)
        twice = self.lead(Source.INSTAGRAM_FORM, Kind.HIRING, 2, arrived=self.now - timedelta(days=2, hours=3), status=Status.CALLED, form="Field engineer hiring test, rest of state", campaign=campaign, ad_set=campaign.ad_sets.get(external_id="sample-1-2"))
        twice.enquiries, twice.received_at = 2, again
        twice.save()
        Activity.objects.create(lead=twice, kind="repeat", text="Enquired again from Website, Career page", created_at=again)
        for ad in (ad_set, campaign.ad_sets.get(external_id="sample-1-2")):
            stat = ad.stats.order_by("-date").first() if ad == ad_set else ad.stats.filter(date=timezone.localdate(twice.first_received_at)).first()
            if stat:
                stat.leads += 1
                stat.save()
        Lead.objects.filter(pk=lead.pk).update(assigned_to=self.managers[0])

    def question(self):
        good, best = AdSet.objects.get(external_id="sample-1-2"), AdSet.objects.get(external_id="sample-1-1")
        ChangeRequest.objects.create(
            kind="ad_set_status", ad_set=good, old_value="active", new_value="paused", asked_by="Claude", is_sample=True,
            summary=f"Pause ad set “{good.name}” in {good.campaign.name}",
            reason=f"In the last 7 days it cost ₹{self.cost(good)} per lead. Poster towns brought the same kind of applicants for ₹{self.cost(best)}.",
            created_at=self.now - timedelta(hours=2),
        )
