from datetime import datetime, timedelta
from io import BytesIO
from itertools import count
from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone
from openpyxl import load_workbook
from rest_framework.settings import api_settings
from rest_framework.test import APIClient

from accounts.models import KEYS, Role, User
from connections import inbound
from connections.models import InboundEvent

from . import alerts, phones, secrets, work
from .ingest import Incoming, save_lead
from .models import ChatMessage, ExportLink, Lead, Notification, Preferences, Source, Status


class Base(TestCase):
    def setUp(self):
        cache.clear()
        self.owner_role, self.manager_role = Role.objects.get(is_owner=True), Role.objects.get(name="Manager")
        self.owner = User.objects.create_user(username="owner", password="a-good-pass-1", name="Owner", role=self.owner_role)
        self.manager = User.objects.create_user(username="manager", password="a-good-pass-1", name="Office manager", role=self.manager_role)
        self.as_owner, self.as_manager = APIClient(), APIClient()
        self.as_owner.force_login(self.owner)
        self.as_manager.force_login(self.manager)

    def lead(self, **values):
        values = {"source": Source.FACEBOOK_FORM, "name": "Kumar", "mobile": "90000 10137", "kind": "hiring"} | values
        return save_lead(Incoming(**values))[0]


class PhoneTests(TestCase):
    def test_one_stored_form(self):
        for raw in ("9000010137", "090000 10137", "+91-9000010137", "919000010137", "+91 0 90000 10137", "0091 9000010137"):
            self.assertEqual(phones.normalise(raw), "+919000010137", raw)
        self.assertEqual(phones.normalise("+971 50 123 4567"), "+971501234567")
        for raw in ("", None, "12345", "<test lead>", "call me"):
            self.assertEqual(phones.normalise(raw), "", raw)

    def test_masks(self):
        self.assertEqual(phones.masked("+919000010137"), "+91 ••••• ••137")
        hidden = phones.mask_text("Call 90000 10137 or kumar@example.com before 2026")
        self.assertNotIn("90000", hidden)
        self.assertNotIn("kumar", hidden)
        self.assertIn("2026", hidden)
        self.assertEqual(phones.find_in_text("my number is 90000-10137 thanks"), "+919000010137")


class IngestTests(Base):
    def test_new_lead_is_shared_and_announced(self):
        second = User.objects.create_user(username="two", password="a-good-pass-1", name="Two", role=self.manager_role)
        people = {self.lead(mobile=f"900001{n:04d}").assigned_to for n in range(4)}
        self.assertEqual(people, {self.manager, second})
        self.assertEqual(Notification.objects.filter(user=self.owner, kind="new_lead").count(), 4)

    def test_same_person_again_stays_one_lead(self):
        first = self.lead(received_at=timezone.now() - timedelta(days=3))
        second, created = save_lead(Incoming(source=Source.WEBSITE, name="Kumar S", mobile="+91 9000010137", kind="hiring", town="Avadi"))
        self.assertFalse(created)
        self.assertEqual(first.pk, second.pk)
        self.assertEqual((second.enquiries, second.town, second.name), (2, "Avadi", "Kumar"))
        self.assertGreater(second.received_at, first.received_at)
        # another type, or a closed lead, is new work
        self.assertNotEqual(self.lead(kind="service").pk, first.pk)
        Lead.objects.filter(pk=first.pk).update(status=Status.LOST)
        self.assertNotEqual(self.lead().pk, first.pk)

    def test_type_is_read_from_the_form(self):
        self.assertEqual(self.lead(kind="", ad_or_form="Field engineer hiring test").kind, "hiring")
        self.assertEqual(self.lead(kind="", mobile="9000010138", ad_or_form="Laptop service at home").kind, "service")

    def test_chat_messages_stay_together(self):
        one = self.lead(source=Source.MESSENGER, mobile="", contact_ref="42", message="Hi", kind="")
        two = self.lead(source=Source.MESSENGER, mobile="", contact_ref="42", message="My number is 9000010555", kind="")
        self.assertEqual(one.pk, two.pk)
        self.assertEqual((two.mobile, two.enquiries), ("+919000010555", 1))
        self.assertEqual(two.activities.filter(kind="message").count(), 2)

    def test_a_future_time_is_not_believed(self):
        self.assertLessEqual(self.lead(received_at=timezone.now() + timedelta(days=2)).received_at, timezone.now())


class AccessTests(Base):
    def test_manager_never_gets_the_number(self):
        lead = self.lead(email="kumar@example.com", answers=[{"q": "Other number", "a": "9000010999"}], message="ring 9000010888")
        work.note(lead, "note", "Father: 90000 10777", self.owner)
        for path in ("/api/leads", "/api/leads/board", f"/api/leads/{lead.pk}"):
            text = self.as_manager.get(path).content.decode()
            for secret in ("10137", "0999", "90000", "kumar@"):
                self.assertNotIn(secret, text.replace("••999", ""), path)
        self.assertIn("+91 90000 10137", self.as_owner.get("/api/leads").content.decode())

    def test_owner_preview_gets_the_manager_answer(self):
        lead = self.lead()
        as_manager = {"X-View-As": str(self.manager_role.pk)}
        seen = self.as_owner.get(f"/api/leads/{lead.pk}", headers=as_manager).json()
        self.assertEqual(seen["mobile"], "+91 ••••• ••137")
        self.assertEqual(self.as_owner.get("/api/campaigns", headers=as_manager).status_code, 403)
        self.assertEqual(self.as_owner.get("/api/session", headers=as_manager).json()["user"]["acting"]["name"], "Manager")
        # the header cannot raise a manager to owner
        self.assertEqual(self.as_manager.get("/api/campaigns", headers={"X-View-As": str(self.owner_role.pk)}).status_code, 403)

    def test_manager_search_cannot_guess_numbers(self):
        self.lead()
        shown = lambda q: self.as_manager.get("/api/leads", {"q": q}).json()["stats"]["shown"]  # noqa: E731
        self.assertEqual([shown("90000"), shown("10137"), shown("9000010137"), shown("kumar")], [0, 0, 1, 1])
        self.assertEqual(self.as_owner.get("/api/leads", {"q": "10137"}).json()["stats"]["shown"], 1)

    def test_owner_only_pages(self):
        for path in ("/api/campaigns", "/api/changes", "/api/connections", "/api/people", "/api/roles", "/api/rules", "/api/exports", "/api/claude-keys"):
            self.assertEqual(self.as_manager.get(path).status_code, 403, path)
            self.assertEqual(APIClient().get(path).status_code, 401, path)
            self.assertEqual(self.as_owner.get(path).status_code, 200, path)
        lead = self.lead()
        self.assertEqual(self.as_manager.delete(f"/api/leads/{lead.pk}").status_code, 403)
        self.assertEqual(self.as_manager.patch(f"/api/leads/{lead.pk}", {"mobile": "9000010000"}, format="json").status_code, 403)

    def test_calling(self):
        lead = self.lead()
        call = lambda: self.as_manager.post(f"/api/leads/{lead.pk}/contact", {"channel": "call"}, format="json")  # noqa: E731
        self.assertEqual(call().json()["url"], "tel:+919000010137")
        self.assertTrue(lead.activities.filter(kind="call", actor=self.manager).exists())
        lead.assigned_to = None
        lead.save()
        self.assertEqual(call().status_code, 403)
        lead.assigned_to = self.manager
        lead.save()
        Role.objects.filter(pk=self.manager_role.pk).update(can=["work"])
        self.assertEqual(call().status_code, 403)

    def test_sign_in(self):
        client = APIClient(enforce_csrf_checks=True)
        wrong = client.post("/api/session", {"username": "owner", "password": "no"}, format="json")
        self.assertEqual(wrong.status_code, 400)
        right = client.post("/api/session", {"username": "OWNER ", "password": "a-good-pass-1"}, format="json")
        self.assertEqual(right.json()["user"]["role"]["name"], "Owner")
        # changing data needs the CSRF token
        self.assertEqual(client.post("/api/notifications", {}, format="json").status_code, 403)
        token = client.cookies["leads_csrf"].value
        self.assertEqual(client.post("/api/notifications", {}, format="json", headers={"X-CSRFToken": token}).status_code, 204)

    def test_the_last_owner_stays(self):
        answer = self.as_owner.patch(f"/api/people/{self.owner.pk}", {"role": self.manager_role.pk}, format="json")
        self.assertEqual(answer.status_code, 400)
        self.owner.refresh_from_db()
        self.assertEqual(self.owner.role, self.owner_role)


class RoleTests(Base):
    """Roles the owner makes: each right opens exactly one thing, and leads outside the role do not exist for it."""

    def person(self, name, can=(), sees="all"):
        made = self.as_owner.post("/api/roles", {"name": name, "can": list(can), "sees": sees}, format="json")
        self.assertEqual(made.status_code, 201, made.content)
        added = self.as_owner.post(
            "/api/people", {"name": name, "username": name.lower(), "password": "a-good-pass-1", "role": made.json()["id"]}, format="json"
        )
        self.assertEqual(added.status_code, 201, added.content)
        client = APIClient()
        client.force_login(User.objects.get(username=name.lower()))
        return client, User.objects.get(username=name.lower())

    def test_each_right_opens_its_own_door(self):
        lead = self.lead()
        doors = {
            "campaigns": ("get", "/api/campaigns", None),
            "connections": ("get", "/api/connections", None),
            "export": ("post", "/api/exports/preview", {"columns": ["name"]}),
            "work": ("patch", f"/api/leads/{lead.pk}", {"status": "called"}),
            "assign": ("patch", f"/api/leads/{lead.pk}", {"assigned_to": self.owner.pk}),
            "edit": ("patch", f"/api/leads/{lead.pk}", {"town": "Avadi"}),
        }
        for right in doors:
            client, _ = self.person(f"Only-{right}", [right])
            for door, (method, path, body) in doors.items():
                answer = getattr(client, method)(path, body, format="json")
                self.assertEqual(answer.status_code, 200 if door == right else 403, f"{right} at {door}")
            for path in ("/api/people", "/api/roles", "/api/claude-keys", "/api/changes"):
                self.assertEqual(client.get(path).status_code, 403, path)
            self.assertEqual(client.delete("/api/sample-data").status_code, 403)
        nothing, _ = self.person("Nothing")
        for method, path, body in (
            ("post", f"/api/leads/{lead.pk}/notes", {"text": "x"}),
            ("post", f"/api/leads/{lead.pk}/outcome", {"outcome": "no_answer"}),
            ("post", f"/api/leads/{lead.pk}/contact", {"channel": "call"}),
            ("post", "/api/leads", {"name": "A", "mobile": "9000010999", "kind": "service"}),
            ("post", "/api/leads/bulk", {"ids": [lead.pk], "status": "lost"}),
            ("post", "/api/campaigns/status", {"campaign": 1, "status": "paused"}),
            ("delete", f"/api/leads/{lead.pk}", None),
        ):
            self.assertEqual(getattr(nothing, method)(path, body, format="json").status_code, 403, path)
        self.assertEqual(nothing.get(f"/api/leads/{lead.pk}").status_code, 200)

    def test_own_leads_only(self):
        client, me = self.person("Telecaller", ["work", "call", "export", "assign"], sees="own")
        Lead.objects.all().delete()
        mine, other = self.lead(name="Mine"), self.lead(name="Other", mobile="9000010200")
        Lead.objects.filter(pk=mine.pk).update(assigned_to=me)
        Lead.objects.filter(pk=other.pk).update(assigned_to=self.manager)
        seen = client.get("/api/leads").json()
        self.assertEqual([lead["name"] for lead in seen["leads"]], ["Mine"])
        self.assertEqual((seen["stats"]["shown"], seen["sources"], seen["queues"]["unassigned"]), (1, {"facebook_form": 1}, 0))
        self.assertEqual(sum(c["count"] for c in client.get("/api/leads/board").json()["columns"]), 1)
        self.assertEqual(client.get("/api/pulse").json()["new"], 1)
        self.assertEqual(client.post("/api/exports/preview", {"columns": ["name"]}, format="json").json()["count"], 1)
        for method, path, body in (
            ("get", "", None), ("patch", "", {"status": "lost"}), ("post", "/notes", {"text": "x"}),
            ("post", "/outcome", {"outcome": "lost"}), ("post", "/contact", {"channel": "call"}),
        ):
            self.assertEqual(getattr(client, method)(f"/api/leads/{other.pk}{path}", body, format="json").status_code, 404, path)
        self.assertEqual(client.post("/api/leads/bulk", {"ids": [other.pk], "status": "lost"}, format="json").json()["changed"], 0)
        self.assertEqual(client.post(f"/api/leads/{mine.pk}/contact", {"channel": "call"}, format="json").status_code, 200)
        # a lead they add stays with them, and one that a colleague has is not shown
        added = client.post("/api/leads", {"name": "New", "mobile": "9000010300", "kind": "service"}, format="json")
        self.assertEqual(added.json()["lead"]["assigned_to"]["id"], me.pk)
        taken = client.post("/api/leads", {"name": "X", "mobile": "9000010200", "kind": "hiring"}, format="json")
        self.assertEqual(taken.status_code, 400)
        self.assertNotIn("Other", taken.content.decode())

    def test_one_type_of_lead(self):
        client, me = self.person("Hr", ["work"], sees="hiring")
        job, repair = self.lead(), self.lead(name="Repair", kind="service", mobile="9000010200")
        self.assertEqual([lead["id"] for lead in client.get("/api/leads").json()["leads"]], [job.pk])
        self.assertEqual(client.get(f"/api/leads/{repair.pk}").status_code, 404)
        Lead.objects.filter(pk=repair.pk).update(assigned_to=me)  # given to them: now it shows
        self.assertEqual(client.get(f"/api/leads/{repair.pk}").status_code, 200)

    def test_same_number_does_not_reveal_another_lead(self):
        client, _ = self.person("Hr", [], sees="hiring")
        job = self.lead()
        self.lead(kind="service")
        self.assertEqual(client.get(f"/api/leads/{job.pk}").json()["other_leads"], [])
        self.assertEqual(len(self.as_owner.get(f"/api/leads/{job.pk}").json()["other_leads"]), 1)

    def test_excel_hides_numbers_like_the_screen(self):
        self.lead(name="Kumar 9000010137", email="kumar@example.com", answers=[{"q": "Other", "a": "9000010999"}])
        client, _ = self.person("Report", ["export"])
        body = {"columns": ["name", "mobile", "email", "answers"]}
        text = client.post("/api/exports/preview", body, format="json").content.decode()
        token = client.post("/api/exports", body, format="json").json()["token"]
        file = APIClient().post("/api/exports/redeem", {"token": token}, format="json")
        sheet = load_workbook(BytesIO(file.content)).active
        for shown in (text, " ".join(str(c.value) for c in sheet[2])):
            for secret in ("90000", "kumar@", "0137"):
                self.assertNotIn(secret, shown)

    def test_new_leads_go_to_roles_that_take_them(self):
        Role.objects.filter(pk=self.manager_role.pk).update(can=["work"])
        self.assertIsNone(self.lead().assigned_to)
        _, hr = self.person("Hr", ["share"], sees="hiring")
        _, desk = self.person("Desk", ["share"], sees="service")
        self.assertEqual(self.lead(mobile="9000010200").assigned_to, hr)
        self.assertEqual(self.lead(mobile="9000010300", kind="service").assigned_to, desk)

    def test_making_and_removing(self):
        make = lambda **body: self.as_owner.post("/api/roles", body, format="json")  # noqa: E731
        made = make(name="  Tele   caller ", can=["ads", "edit"], sees="own").json()
        self.assertEqual(made["name"], "Tele caller")
        self.assertEqual(made["can"], ["numbers", "edit", "campaigns", "ads"])  # a right brings the one it needs
        for bad in ({"name": ""}, {"name": "tele CALLER"}, {"name": "A", "can": ["owner"]}, {"name": "A", "sees": "none"}):
            self.assertEqual(make(**bad).status_code, 400, bad)
        change = lambda pk, body: self.as_owner.patch(f"/api/roles/{pk}", body, format="json")  # noqa: E731
        self.assertEqual(change(made["id"], {"can": []}).json()["can"], [])
        self.assertEqual(change(self.owner_role.pk, {"name": "Boss"}).status_code, 400)
        self.assertEqual(self.as_owner.delete(f"/api/roles/{self.owner_role.pk}").status_code, 400)
        self.assertEqual(self.as_owner.delete(f"/api/roles/{self.manager_role.pk}").status_code, 400)  # someone has it
        self.assertEqual(self.as_owner.delete(f"/api/roles/{made['id']}").status_code, 204)
        self.assertEqual(self.as_manager.post("/api/roles", {"name": "Boss", "can": KEYS}, format="json").status_code, 403)

    def test_a_changed_role_works_at_once(self):
        before = self.as_manager.get("/api/pulse").json()["access"]
        self.as_owner.patch(f"/api/roles/{self.manager_role.pk}", {"can": ["campaigns"]}, format="json")
        self.assertEqual(self.as_manager.get("/api/campaigns").status_code, 200)
        self.assertNotEqual(self.as_manager.get("/api/pulse").json()["access"], before)


class WorkTests(Base):
    def test_no_answer_plans_the_next_call(self):
        lead = self.lead()
        seen = self.as_manager.post(f"/api/leads/{lead.pk}/outcome", {"outcome": "no_answer"}, format="json").json()
        self.assertEqual(seen["status"], "called")
        self.assertGreater(datetime.fromisoformat(seen["follow_up_at"]), timezone.now())
        self.assertIsNotNone(seen["first_contact_at"])
        late = timezone.make_aware(datetime(2026, 12, 16, 22, 30))
        self.assertEqual(timezone.localtime(work.next_call_time(late)).strftime("%d %H:%M"), "17 10:00")

    def test_no_answer_keeps_an_interested_lead(self):
        lead = self.lead()
        work.set_status(lead, "interested")
        lead.save()
        seen = self.as_owner.post(f"/api/leads/{lead.pk}/outcome", {"outcome": "no_answer"}, format="json").json()
        self.assertEqual(seen["status"], "interested")

    def test_closing_removes_the_follow_up(self):
        lead = self.lead()
        soon = (timezone.now() + timedelta(hours=1)).isoformat()
        self.as_manager.patch(f"/api/leads/{lead.pk}", {"follow_up_at": soon}, format="json")
        seen = self.as_manager.patch(f"/api/leads/{lead.pk}", {"status": "lost", "reason": "Too far"}, format="json").json()
        self.assertEqual((seen["follow_up_at"], seen["lost_reason"]), (None, "Too far"))
        self.assertEqual(self.as_manager.patch(f"/api/leads/{lead.pk}", {"follow_up_at": soon}, format="json").status_code, 400)

    def test_queues(self):
        old = self.lead(received_at=timezone.now() - timedelta(days=20))
        self.lead(mobile="9000010200")
        due = self.lead(mobile="9000010300")
        work.set_status(due, "called")
        due.follow_up_at = timezone.now() - timedelta(minutes=5)
        due.save()
        seen = self.as_owner.get("/api/leads", {"queue": "action", "days": "any"}).json()
        self.assertEqual([lead["id"] for lead in seen["leads"]], [due.pk, old.pk])
        self.assertEqual(seen["queues"]["action"], 2)
        self.assertEqual(self.as_owner.get("/api/leads", {"days": "7"}).json()["stats"]["shown"], 2)

    def test_bulk(self):
        ids = [self.lead(mobile=f"900002{n:04d}").pk for n in range(3)]
        self.as_manager.post("/api/leads/bulk", {"ids": ids, "status": "called", "assigned_to": self.owner.pk}, format="json")
        self.assertEqual(Lead.objects.filter(status="called", assigned_to=self.owner).count(), 3)


class AlertTests(Base):
    def test_late_lead_is_mentioned_once(self):
        prefs = Preferences.load()
        prefs.chat_webhook = secrets.seal("https://hooks.slack.com/services/x")
        prefs.save()
        self.lead(received_at=timezone.now() - timedelta(hours=5))
        Notification.objects.all().delete()
        ChatMessage.objects.all().delete()
        alerts.send_reminders()
        alerts.send_reminders()
        self.assertEqual(Notification.objects.filter(kind="reminder").count(), 2)  # the manager and the owner
        message = ChatMessage.objects.get()
        self.assertNotIn("10137", message.text)
        with patch("leads.alerts.post_to_chat", return_value="") as post:
            alerts.send_chat_messages()
            alerts.send_chat_messages()
        self.assertEqual(post.call_count, 1)

    def test_follow_up_reminder_comes_again_for_a_new_time(self):
        lead = self.lead()
        Lead.objects.filter(pk=lead.pk).update(status="called", follow_up_at=timezone.now() - timedelta(minutes=1))
        alerts.send_reminders()
        alerts.send_reminders()
        self.assertEqual(Notification.objects.filter(kind="follow_up").count(), 1)
        later = timezone.now() + timedelta(hours=3)
        Lead.objects.filter(pk=lead.pk).update(follow_up_at=later)
        alerts.send_reminders(later + timedelta(minutes=1))
        self.assertEqual(Notification.objects.filter(kind="follow_up").count(), 2)

    def test_daily_summary_once_a_day(self):
        self.lead()
        Notification.objects.all().delete()
        evening = timezone.make_aware(datetime.combine(timezone.localdate(), datetime.min.time())) + timedelta(hours=20)
        alerts.send_daily_summary(evening)
        self.assertEqual(Notification.objects.count(), 0)
        alerts.send_daily_summary(evening + timedelta(minutes=31))
        alerts.send_daily_summary(evening + timedelta(minutes=40))
        self.assertIn("1 new lead (1 hiring, 0 service)", Notification.objects.get(kind="summary").text)

    def test_chat_address_must_be_a_chat(self):
        for url in ("http://hooks.slack.com/x", "https://evil.example/x", "https://hooks.slack.com.evil.example/x", "https://169.254.169.254/"):
            self.assertEqual(self.as_owner.patch("/api/rules", {"chat_webhook": url}, format="json").status_code, 400, url)
        with patch("leads.alerts.post_to_chat", return_value=""):
            saved = self.as_owner.patch("/api/rules", {"chat_webhook": "https://hooks.slack.com/services/T0/B0/secret1234"}, format="json")
        self.assertEqual(saved.json()["chat_webhook"], "••••1234")
        self.assertNotIn("secret1234", Preferences.load().chat_webhook)

    def test_two_workers_never_do_the_same_job(self):
        """While a new version starts, the old and the new worker run together and can read the same rows."""
        prefs = Preferences.load()
        prefs.chat_webhook = secrets.seal("https://hooks.slack.com/services/x")
        prefs.save()
        ChatMessage.objects.create(text="hello")
        with patch("leads.alerts.post_to_chat", side_effect=lambda *_: alerts.send_chat_messages() or "") as post:
            alerts.send_chat_messages()
        self.assertEqual(post.call_count, 1)
        self.assertIsNotNone(ChatMessage.objects.get().sent_at)
        event = InboundEvent.objects.create(source="website", external_id="1", payload={}, next_try_at=timezone.now())
        with patch("connections.inbound.work_on", side_effect=lambda _: inbound.retry_waiting()) as work_on:
            inbound.retry_waiting()
        self.assertEqual([call.args[0].pk for call in work_on.call_args_list], [event.pk])


class LiveTests(Base):
    @override_settings(VISITOR_HEADER="X-Vercel-Forwarded-For")
    def test_limits_count_the_visitor_and_not_vercel(self):
        def sign_in(visitor):
            headers = {"X-Vercel-Forwarded-For": visitor, "X-Forwarded-For": "76.76.21.9"}
            with patch.object(api_settings, "NUM_PROXIES", 1):
                return APIClient().post("/api/session", {"username": f"x{next(number)}", "password": "wrong"}, format="json", headers=headers).status_code

        number = count()
        self.assertEqual([sign_in("203.0.113.7") for _ in range(11)], [400] * 10 + [429])
        self.assertEqual(sign_in("203.0.113.8"), 400)

    def test_no_proxy_may_keep_an_answer(self):
        for answer in (self.as_owner.get("/api/leads"), self.as_owner.get("/api/session"), APIClient().get("/api/leads"), self.client.get("/api/health")):
            self.assertEqual(answer["Cache-Control"], "no-store")

    def test_guessing_one_password_from_many_addresses_is_stopped(self):
        codes = [
            APIClient(REMOTE_ADDR=f"10.0.{n}.1").post("/api/session", {"username": "Owner", "password": "wrong"}, format="json").status_code
            for n in range(61)
        ]
        self.assertEqual((codes[0], codes[59], codes[60]), (400, 400, 429))
        other = APIClient(REMOTE_ADDR="10.1.0.1").post("/api/session", {"username": "manager", "password": "a-good-pass-1"}, format="json")
        self.assertEqual(other.status_code, 200)


class ExportTests(Base):
    def make(self, **data):
        data = {"columns": ["name", "mobile", "received", "answers"]} | data
        return self.as_owner.post("/api/exports", data, format="json")

    def test_file_once(self):
        self.lead(name="=HYPERLINK(\"http://x\")", answers=[{"q": "Two-wheeler", "a": "Yes"}])
        made = self.make().json()
        self.assertEqual(made["rows"], 1)
        self.assertFalse(ExportLink.objects.filter(token_hash=made["token"]).exists())
        anyone = APIClient()
        answer = anyone.post("/api/exports/redeem", {"token": made["token"]}, format="json")
        sheet = load_workbook(BytesIO(answer.content)).active
        self.assertEqual([c.value for c in sheet[1]], ["Name", "Mobile", "Received", "Form answers"])
        self.assertEqual((sheet["A2"].data_type, sheet["B2"].value, sheet["D2"].value), ("s", "+91 90000 10137", "Two-wheeler: Yes"))
        self.assertIsInstance(sheet["C2"].value, datetime)
        self.assertEqual(anyone.post("/api/exports/redeem", {"token": made["token"]}, format="json").status_code, 400)

    def test_file_ends_after_15_minutes(self):
        self.lead()
        token = self.make().json()["token"]
        ExportLink.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(APIClient().post("/api/exports/redeem", {"token": token}, format="json").status_code, 400)

    def test_filters_and_rights(self):
        self.lead(received_at=timezone.now() - timedelta(days=10))
        self.lead(mobile="9000010200", source=Source.WEBSITE)
        today = str(timezone.localdate())
        self.assertEqual(self.make(**{"from": today, "to": today}).json()["rows"], 1)
        self.assertEqual(self.make(source="website").json()["rows"], 1)
        self.assertEqual(self.make(source="whatsapp").status_code, 400)
        self.assertEqual(self.make(columns=["password"]).status_code, 400)
        self.assertEqual(self.as_manager.post("/api/exports", {"columns": ["name"]}, format="json").status_code, 403)
