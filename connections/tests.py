import hashlib
import hmac
import json
from datetime import timedelta
from unittest.mock import patch

from django.utils import timezone
from rest_framework.test import APIClient

from ads.models import AdSet, Campaign, ChangeRequest, DailyStat
from leads.models import Lead, Notification
from leads.tests import Base

from . import inbound, meta
from .models import ClaudeKey, Connection, InboundEvent

LEAD = {
    "id": "777", "created_time": "2026-12-16T08:49:14+0000", "platform": "ig", "form_id": "55",
    "campaign_id": "c1", "campaign_name": "Field engineer hiring test", "adset_id": "s1", "adset_name": "Poster towns",
    "field_data": [
        {"name": "full_name", "values": ["Kumar S"]}, {"name": "phone_number", "values": ["+919000010137"]},
        {"name": "city", "values": ["Avadi"]}, {"name": "do_you_have_a_two-wheeler?", "values": ["yes"]},
    ],
}


class Hooks(Base):
    def setUp(self):
        super().setUp()
        self.out = APIClient()
        self.meta = Connection.get("meta")
        self.meta.set_secret("app_secret", "s3cret-app")
        self.meta.set_secret("access_token", "EAAtoken-1234567890")
        self.meta.config = {"page_id": "9", "ad_account_id": "act_5"}
        self.meta.enabled = True
        self.meta.save()

    def turn_on(self, key):
        connection = Connection.get(key)
        connection.enabled = True
        connection.save()
        return connection

    def send(self, data, secret="s3cret-app"):
        body = json.dumps(data).encode()
        signature = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        return self.out.post("/api/in/meta", body, content_type="application/json", headers={"X-Hub-Signature-256": signature})

    @staticmethod
    def leadgen(lead_id="777"):
        return {"object": "page", "entry": [{"id": "9", "changes": [{"field": "leadgen", "value": {"leadgen_id": lead_id, "form_id": "55"}}]}]}


class MetaTests(Hooks):
    def test_address_check(self):
        ask = {"hub.mode": "subscribe", "hub.verify_token": self.meta.hook_key, "hub.challenge": "1234"}
        self.assertEqual(self.out.get("/api/in/meta", ask).content, b"1234")
        self.assertEqual(self.out.get("/api/in/meta", ask | {"hub.verify_token": "x"}).status_code, 403)

    def test_signature(self):
        self.assertEqual(self.send(self.leadgen(), secret="wrong").status_code, 403)
        self.assertEqual(self.out.post("/api/in/meta", self.leadgen(), format="json").status_code, 403)
        self.assertEqual(InboundEvent.objects.count(), 0)

    def test_form_lead_once(self):
        with patch("connections.meta.get_lead", return_value=LEAD), patch("connections.meta.form_name", return_value="Engineer form"):
            self.assertEqual(self.send(self.leadgen()).status_code, 200)
            self.send(self.leadgen())
        lead = Lead.objects.get()
        self.assertEqual(
            (lead.name, lead.mobile, lead.town, lead.source, lead.kind, lead.ad_or_form),
            ("Kumar S", "+919000010137", "Avadi", "instagram_form", "hiring", "Engineer form"),
        )
        self.assertEqual(lead.answers, [{"q": "Do you have a two-wheeler?", "a": "yes"}])
        self.assertEqual((lead.campaign.name, lead.ad_set.name), ("Field engineer hiring test", "Poster towns"))
        self.assertEqual(lead.received_at.isoformat(), "2026-12-16T08:49:14+00:00")
        self.assertEqual(lead.enquiries, 1)

    def test_a_failed_lead_is_tried_again(self):
        with patch("connections.meta.get_lead", side_effect=meta.GraphError("Token has expired")):
            self.assertEqual(self.send(self.leadgen()).status_code, 200)
        self.assertEqual(Lead.objects.count(), 0)
        card = next(c for c in self.as_owner.get("/api/connections").json() if c["key"] == "meta")
        self.assertEqual((card["status"], card["error"]), ("error", "Token has expired"))
        InboundEvent.objects.update(next_try_at=timezone.now())
        with patch("connections.meta.get_lead", return_value=LEAD), patch("connections.meta.form_name", return_value=""):
            inbound.retry_waiting()
        self.assertEqual(Lead.objects.count(), 1)
        self.assertEqual(InboundEvent.objects.get().status, "done")

    def test_owner_hears_about_a_lost_lead(self):
        with patch("connections.meta.get_lead", side_effect=meta.GraphError("No")):
            self.send(self.leadgen())
            for _ in range(8):
                InboundEvent.objects.update(next_try_at=timezone.now())
                inbound.retry_waiting()
        self.assertEqual(InboundEvent.objects.get().status, "failed")
        self.assertEqual(Notification.objects.filter(kind="problem").count(), 1)

    def test_meta_test_lead_is_not_a_lead(self):
        test = LEAD | {"field_data": [{"name": "full_name", "values": ["<test lead: dummy data for full_name>"]}]}
        with patch("connections.meta.get_lead", return_value=test):
            self.send(self.leadgen())
        self.assertEqual(Lead.objects.count(), 0)
        self.assertEqual(InboundEvent.objects.get().status, "ignored")

    def test_whatsapp(self):
        data = {"object": "whatsapp_business_account", "entry": [{"changes": [{"field": "messages", "value": {
            "contacts": [{"wa_id": "919000010137", "profile": {"name": "Kumar"}}],
            "messages": [{"from": "919000010137", "id": "wamid.1", "timestamp": "1781600000", "type": "text", "text": {"body": "Is the engineer job open?"},
                          "referral": {"headline": "Engineer jobs"}}],
        }}]}]}
        self.send(data)
        self.assertEqual(Lead.objects.count(), 0)  # not turned on yet
        self.turn_on("whatsapp")
        self.send(data)
        lead = Lead.objects.get()
        self.assertEqual((lead.name, lead.mobile, lead.kind, lead.ad_or_form), ("Kumar", "+919000010137", "hiring", "Engineer jobs"))

    def test_page_and_instagram_messages(self):
        self.turn_on("messenger")
        self.turn_on("instagram_dm")
        item = {"sender": {"id": "42"}, "timestamp": 1781600000000, "message": {"mid": "m1", "text": "Hi"}}
        echo = {"sender": {"id": "9"}, "timestamp": 1781600000000, "message": {"mid": "m2", "text": "Hello", "is_echo": True}}
        with patch("connections.meta.person_name", return_value="Kumar"):
            self.send({"object": "page", "entry": [{"messaging": [item, echo]}]})
            self.send({"object": "instagram", "entry": [{"messaging": [item | {"message": {"mid": "m3", "text": "Hi"}}]}]})
        self.assertEqual(sorted(Lead.objects.values_list("source", flat=True)), ["instagram_dm", "messenger"])

    def test_secrets_stay_here(self):
        text = self.as_owner.get("/api/connections/meta").content.decode()
        self.assertNotIn("s3cret-app", text)
        self.assertNotIn("EAAtoken", text)
        self.assertNotIn("EAAtoken", Connection.get("meta").sealed)
        # an empty box keeps the saved secret
        self.as_owner.patch("/api/connections/meta", {"access_token": "", "page_id": "10"}, format="json")
        saved = Connection.get("meta")
        self.assertEqual((saved.secrets["access_token"], saved.config["page_id"]), ("EAAtoken-1234567890", "10"))

    def test_lead_count_is_not_doubled(self):
        actions = [{"action_type": "lead", "value": "4"}, {"action_type": "onsite_conversion.lead_grouped", "value": "4"}, {"action_type": "link_click", "value": "30"}]
        self.assertEqual(meta.count_leads(actions), 4)
        self.assertEqual(meta.count_leads(None), 0)

    def test_a_deleted_lead_stays_deleted(self):
        with patch("connections.meta.get_lead", return_value=LEAD), patch("connections.meta.form_name", return_value=""):
            self.send(self.leadgen())
            self.as_owner.delete(f"/api/leads/{Lead.objects.get().pk}")
            self.send(self.leadgen())
        with patch("connections.meta.new_leads", return_value=[LEAD]):
            inbound.catch_up_meta()
        self.assertEqual(Lead.objects.count(), 0)
        self.assertEqual(InboundEvent.objects.get().payload, {})


class OtherSources(Hooks):
    def test_website(self):
        site = Connection.get("website")
        address, form = f"/api/in/website/{site.hook_key}", {"name": "Kumar", "mobile": "9000010137", "message": "Screen broken", "Laptop brand": "HP", "seconds": "14"}
        self.assertEqual(self.out.post(address, form, format="json").status_code, 404)
        self.turn_on("website")
        answer = self.out.post(address, form, format="json")
        self.assertEqual((answer.status_code, answer["Access-Control-Allow-Origin"]), (201, "*"))
        lead = Lead.objects.get()
        self.assertEqual((lead.kind, lead.answers), ("service", [{"q": "Laptop brand", "a": "HP"}]))
        self.assertEqual(self.out.post(address, form | {"mobile": "123"}, format="json").status_code, 400)
        self.assertEqual(self.out.post(address, {"name": "Form post", "mobile": "9000010138"}).status_code, 201)
        self.assertEqual(self.out.options(address)["Access-Control-Allow-Methods"], "POST, OPTIONS")

    def test_spam_waits_for_the_owner(self):
        site = self.turn_on("website")
        address = f"/api/in/website/{site.hook_key}"
        for extra in ({"company_site": "x"}, {"seconds": "0"}, {"message": "http://a.example http://b.example"}):
            self.assertEqual(self.out.post(address, {"name": "Bot", "mobile": "9000010137"} | extra, format="json").status_code, 201)
        self.assertEqual(Lead.objects.count(), 0)
        event = InboundEvent.objects.filter(status="spam").first()
        self.assertEqual(self.as_owner.post(f"/api/deliveries/{event.pk}").status_code, 200)
        self.assertEqual(Lead.objects.count(), 1)

    def test_website_limit(self):
        address = f"/api/in/website/{self.turn_on('website').hook_key}"
        codes = [self.out.post(address, {"name": "A", "mobile": "9000010137"}, format="json").status_code for _ in range(21)]
        self.assertEqual((codes[19], codes[20]), (201, 429))

    def test_google(self):
        key = self.turn_on("google_ads").hook_key
        data = {"lead_id": "g1", "campaign_id": 123456, "adgroup_id": 99, "google_key": key, "form_id": 1, "api_version": "1.0", "user_column_data": [
            {"column_id": "FULL_NAME", "string_value": "Kumar"}, {"column_id": "PHONE_NUMBER", "string_value": "+919000010137"},
            {"column_id": "CITY", "string_value": "Avadi"}, {"column_id": "JOB_TITLE", "string_value": "Teacher"}]}
        self.assertEqual(self.out.post("/api/in/google-ads", data | {"google_key": "no"}, format="json").status_code, 403)
        self.assertEqual(self.out.post("/api/in/google-ads", data | {"is_test": True}, format="json").status_code, 200)
        self.assertEqual(Lead.objects.count(), 0)
        for _ in range(2):
            self.assertEqual(self.out.post("/api/in/google-ads", data, format="json").json(), {})
        lead = Lead.objects.get()
        self.assertEqual((lead.name, lead.town, lead.campaign.external_id, lead.answers), ("Kumar", "Avadi", "123456", [{"q": "Job title", "a": "Teacher"}]))
        self.assertNotIn(key, json.dumps(list(InboundEvent.objects.values_list("payload", flat=True))))

        row = {"campaign_id": "123456", "campaign": "Laptop repair near me", "campaign_status": "ENABLED", "ad_group_id": "99", "ad_group": "Repair", "ad_group_status": "PAUSED", "date": "2026-12-16", "cost": 125.404, "clicks": "12", "impressions": 400, "leads": 2.0}
        spend = lambda **more: self.out.post("/api/in/google-ads-spend", {"key": key, "rows": [row | more, {"bad": 1}]}, format="json")  # noqa: E731
        self.assertEqual(spend().json(), {"saved": 1})
        spend(cost=130)
        stat = DailyStat.objects.get()
        self.assertEqual((float(stat.spend), stat.clicks, stat.leads, stat.ad_set.status, stat.ad_set.campaign.name), (130.0, 12, 2, "paused", "Laptop repair near me"))

    def test_indiamart(self):
        key = self.turn_on("indiamart").hook_key
        data = {"CODE": 200, "STATUS": "SUCCESS", "RESPONSE": {
            "UNIQUE_QUERY_ID": "621654886", "QUERY_TYPE": "B", "QUERY_TIME": "2026-12-10 11:17:14", "SENDER_NAME": "Arun", "SENDER_MOBILE": "+91-9000010137",
            "SENDER_CITY": "Chennai", "QUERY_PRODUCT_NAME": "Laptop repair", "QUERY_MESSAGE": "Need service<br>for 10 laptops", "SENDER_COMPANY": ""}}
        self.assertEqual(self.out.post("/api/in/indiamart/wrong", data, format="json").status_code, 404)
        for _ in range(2):
            self.assertEqual(self.out.post(f"/api/in/indiamart/{key}", data, format="json").status_code, 200)
        lead = Lead.objects.get()
        self.assertEqual((lead.ad_or_form, lead.mobile, lead.answers), ("Buy lead", "+919000010137", [{"q": "Product", "a": "Laptop repair"}]))
        self.assertEqual(timezone.localtime(lead.received_at).strftime("%d %H:%M"), "10 11:17")
        self.assertTrue(lead.activities.filter(text="Need service\nfor 10 laptops").exists())


class ClaudeTests(Hooks):
    def setUp(self):
        super().setUp()
        made = self.as_owner.post("/api/claude-keys", {"name": "Claude"}, format="json").json()
        self.key = made["token"]
        self.campaign = Campaign.objects.create(platform="meta", external_id="c1", name="Hiring")
        self.ad_set = AdSet.objects.create(campaign=self.campaign, external_id="s1", name="Rest of state")

    def ask(self, method, params=None, key=None):
        message = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
        return self.out.post("/mcp", message, format="json", headers={"Authorization": f"Bearer {key or self.key}"})

    def tool(self, name, **args):
        return self.ask("tools/call", {"name": name, "arguments": args}).json()["result"]

    def test_key(self):
        self.assertEqual(self.ask("ping", key="leads_wrong").status_code, 401)
        self.assertEqual(self.ask("ping").json()["result"], {})
        self.assertEqual(self.as_owner.post("/mcp", {"jsonrpc": "2.0", "id": 1, "method": "ping"}, format="json").status_code, 401)
        self.as_owner.delete(f"/api/claude-keys/{ClaudeKey.objects.get().pk}")
        self.assertEqual(self.ask("ping").status_code, 401)

    def test_protocol(self):
        hello = self.ask("initialize", {"protocolVersion": "2025-06-18"}).json()["result"]
        self.assertEqual(hello["protocolVersion"], "2025-06-18")
        note = self.out.post("/mcp", {"jsonrpc": "2.0", "method": "notifications/initialized"}, format="json", headers={"Authorization": f"Bearer {self.key}"})
        self.assertEqual(note.status_code, 202)
        self.assertEqual(len(self.ask("tools/list").json()["result"]["tools"]), 7)
        self.assertEqual(self.ask("nothing/here").json()["error"]["code"], -32601)

    def test_reading_is_masked(self):
        lead = self.lead(message="ring 9000010888")
        for answer in (self.tool("find_leads", query="kumar"), self.tool("get_lead", lead_id=lead.pk)):
            text = answer["content"][0]["text"]
            self.assertIn("Kumar", text)
            self.assertNotIn("90000", text)
        self.assertEqual(json.loads(self.tool("lead_summary")["content"][0]["text"])["total"], 1)
        self.assertTrue(self.tool("get_lead", lead_id=999999)["isError"])

    def test_a_change_waits_for_yes(self):
        self.tool("propose_ad_change", ad_set_id=self.ad_set.pk, action="pause", reason="₹33 per lead")
        self.tool("propose_ad_change", ad_set_id=self.ad_set.pk, action="pause", reason="again")
        change = ChangeRequest.objects.get()
        self.ad_set.refresh_from_db()
        self.assertEqual((change.status, self.ad_set.status), ("pending", "active"))
        self.assertEqual(self.as_manager.post(f"/api/changes/{change.pk}", {"yes": True}, format="json").status_code, 403)
        with patch("connections.meta.set_status") as at_meta:
            self.assertEqual(self.as_owner.post(f"/api/changes/{change.pk}", {"yes": True}, format="json").json()["status"], "done")
            self.assertEqual(self.as_owner.post(f"/api/changes/{change.pk}", {"yes": True}, format="json").status_code, 400)
        at_meta.assert_called_once_with("s1", "paused")
        self.ad_set.refresh_from_db()
        self.assertEqual(self.ad_set.status, "paused")

    def test_meta_says_no(self):
        with patch("connections.meta.set_status", side_effect=meta.GraphError("Missing permission")):
            seen = self.as_owner.post("/api/campaigns/status", {"campaign": self.campaign.pk, "status": "paused"}, format="json").json()
        self.assertEqual((seen["status"], seen["error"]), ("failed", "Meta said no: Missing permission"))
        self.campaign.refresh_from_db()
        self.assertEqual(self.campaign.status, "active")

    def test_lead_change(self):
        lead = self.lead()
        self.tool("propose_lead_change", lead_id=lead.pk, assign_to="owner", reason="asked")
        self.as_owner.post(f"/api/changes/{ChangeRequest.objects.get().pk}", {"yes": True}, format="json")
        lead.refresh_from_db()
        self.assertEqual(lead.assigned_to, self.owner)
        self.assertTrue(self.tool("propose_lead_change", lead_id=lead.pk, assign_to="nobody here", reason="x")["isError"])


class ReportTests(Hooks):
    def test_numbers(self):
        campaign = Campaign.objects.create(platform="meta", external_id="c1", name="Hiring")
        ad_set = AdSet.objects.create(campaign=campaign, external_id="s1", name="Poster towns")
        today = timezone.localdate()
        DailyStat.objects.create(ad_set=ad_set, date=today, spend=90, leads=3, clicks=30)
        DailyStat.objects.create(ad_set=ad_set, date=today - timedelta(days=7), spend=50, leads=1, clicks=9)
        lead = self.lead(campaign=campaign, ad_set=ad_set)
        Lead.objects.filter(pk=lead.pk).update(status="won")
        seen = self.as_owner.get("/api/campaigns", {"days": "7"}).json()
        self.assertEqual((seen["totals"]["spend"], seen["totals"]["cost_per_lead"], seen["before"]["spend"]), (90.0, 30.0, 50.0))
        self.assertEqual((seen["campaigns"][0]["won"], seen["campaigns"][0]["cost_per_won"]), (1, 90.0))
        self.assertEqual([len(seen["by_day"]), seen["by_day"][-1]["leads"]], [7, 3])

    def test_meta_sync(self):
        rows = {
            "act_5/campaigns": [{"id": "c1", "name": "Hiring", "effective_status": "ACTIVE"}],
            "act_5/adsets": [{"id": "s1", "name": "Towns", "effective_status": "CAMPAIGN_PAUSED", "campaign_id": "c1"}],
            "act_5/insights": [{"campaign_id": "c1", "campaign_name": "Hiring", "adset_id": "s1", "adset_name": "Towns", "spend": "120.50", "clicks": "40",
                                "impressions": "900", "date_start": "2026-12-16", "actions": [{"action_type": "lead", "value": "4"}]}],
        }
        with patch("connections.meta.pages", side_effect=lambda path, *a, **k: iter(rows[path])):
            meta.sync_ads()
            meta.sync_ads()
        stat = DailyStat.objects.get()
        self.assertEqual((float(stat.spend), stat.leads, stat.ad_set.status), (120.5, 4, "paused"))
