"""One entry per source. A new source = one entry here, one reader in readers.py and one address in hooks.py."""
from django.conf import settings

from leads.secrets import hint

from .models import Connection

CATALOG = [
    {
        "key": "meta", "title": "Meta ads and lead forms", "color": "#3b50df",
        "about": "Facebook and Instagram lead forms, ad spend and clicks.",
        "fields": [
            {"name": "access_token", "label": "System user access token", "secret": True, "required": True},
            {"name": "app_secret", "label": "App secret", "secret": True, "required": True},
            {"name": "page_id", "label": "Facebook Page ID", "required": True},
            {"name": "ad_account_id", "label": "Ad account ID", "help": "Needed for spend and cost per lead, for example act_1234567890."},
        ],
        "steps": [
            "Open developers.facebook.com, make a Business app, and add your Facebook Page and Instagram account to the same business.",
            "In Business settings, make a system user and give it the Page, the ad account and the app. Create a token with leads_retrieval, pages_show_list, pages_manage_metadata, pages_read_engagement, pages_manage_ads and ads_read. Add ads_management to pause ads from here.",
            "Paste the token, the app secret (App settings, Basic), the Page ID and the ad account ID below, and save.",
            "In the app, open Webhooks and add the callback address and verify token shown here. For Page choose leadgen.",
            "Press Test connection. Then send one lead with Meta's Lead Ads Testing Tool: it appears under Recent deliveries.",
        ],
        "can_test": True, "can_sync": True,
    },
    {
        "key": "website", "title": "Website forms", "color": "#2a1f78",
        "about": "Contact and hiring forms post straight in. Spam check on.",
        "fields": [],
        "steps": [
            "Turn this on.",
            "Give the ready form below to whoever edits the website, or send your own form to the address shown.",
            "Fill the form once on the website. The lead appears in the inbox within a few seconds.",
        ],
    },
    {
        "key": "messenger", "title": "Facebook Page messages", "color": "#6d45ea",
        "about": "People who write to the Page become leads. Uses the Meta connection.",
        "needs": "meta", "fields": [],
        "steps": [
            "First finish Meta ads and lead forms.",
            "Add the pages_messaging permission to the app and token. Meta reviews this before it works for everyone.",
            "In the app's Webhooks, for Page also choose messages. Then turn this on.",
        ],
    },
    {
        "key": "instagram_dm", "title": "Instagram DMs", "color": "#db1c68",
        "about": "Same app as Meta. Needs the Instagram messaging permission.",
        "needs": "meta", "fields": [],
        "steps": [
            "First finish Meta ads and lead forms, and link the Instagram business account to the Page.",
            "Add the instagram_basic and instagram_manage_messages permissions. Meta reviews them.",
            "In Instagram settings, allow access to messages for connected tools. In the app's Webhooks, for Instagram choose messages. Then turn this on.",
        ],
    },
    {
        "key": "whatsapp", "title": "WhatsApp business number", "color": "#17a05d",
        "about": "Chats to the business number become leads, also from click-to-WhatsApp ads.",
        "needs": "meta",
        "fields": [
            {"name": "waba_id", "label": "WhatsApp Business Account ID", "required": True},
            {"name": "phone_number_id", "label": "Phone number ID", "required": True},
        ],
        "steps": [
            "Decide how the number joins: keep using the WhatsApp Business app too (Meta calls it coexistence), or move the number fully to the API.",
            "First finish Meta ads and lead forms. Add whatsapp_business_messaging and whatsapp_business_management to the token.",
            "In the app's Webhooks, for WhatsApp Business Account choose messages. It uses the same callback address.",
            "Paste the two IDs from WhatsApp, API setup, and press Test connection.",
        ],
        "can_test": True,
    },
    {
        "key": "google_ads", "title": "Google Ads lead forms", "color": "#e08a00",
        "about": "Leads arrive by webhook from each form. A small script sends the spend.",
        "fields": [],
        "steps": [
            "Turn this on.",
            "In Google Ads, open the lead form asset, then Export leads, Webhook. Paste the address and key below and press Send test data.",
            "For spend and cost per lead: in Google Ads open Tools, Bulk actions, Scripts. Paste the script below, authorise it, and run it every hour.",
        ],
    },
    {
        "key": "indiamart", "title": "IndiaMART", "color": "#77748f",
        "about": "Buy leads and enquiries arrive through its push API.",
        "fields": [],
        "steps": [
            "Turn this on.",
            "In IndiaMART Lead Manager open Import/Export leads, Push API. Choose Other as the platform and paste the address below.",
            "Confirm with the OTP. New enquiries then arrive by themselves.",
        ],
    },
    {
        "key": "google_business", "title": "Google Business Profile", "color": "#0c7a4b",
        "about": "Reviews and call counts. Google has to approve API access first.",
        "fields": [], "later": True,
        "steps": [
            "Ask for access with Google's Business Profile API form. Approval takes about 2 weeks.",
            "This source is not built yet. It can be added once Google says yes.",
        ],
    },
]
BY_KEY = {item["key"]: item for item in CATALOG}

FORM_SNIPPET = """<form id="lead-form">
  <input name="name" placeholder="Your name" required>
  <input name="mobile" placeholder="Mobile number" inputmode="tel" required>
  <input name="town" placeholder="Town">
  <textarea name="message" placeholder="How can we help?"></textarea>
  <!-- Change to value="hiring" on the job page -->
  <input type="hidden" name="kind" value="service">
  <!-- Hidden from people. Only spam robots fill it. -->
  <input name="company_site" tabindex="-1" autocomplete="off" aria-hidden="true" style="position:absolute;left:-9999px">
  <button>Send</button>
  <p role="status"></p>
</form>
<script>
  (function () {
    var form = document.getElementById("lead-form"), opened = Date.now();
    form.addEventListener("submit", function (event) {
      event.preventDefault();
      var data = Object.fromEntries(new FormData(form)), status = form.querySelector("[role=status]");
      data.page = location.href;
      data.seconds = Math.round((Date.now() - opened) / 1000);
      status.textContent = "Sending...";
      fetch("{address}", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data)
      }).then(function (answer) {
        if (!answer.ok) throw new Error();
        form.reset();
        status.textContent = "Thank you. We will call you soon.";
      }).catch(function () {
        status.textContent = "This did not go through. Please check the mobile number and try again.";
      });
    });
  })();
</script>"""

GOOGLE_SCRIPT = """// Sends the last 14 days of spend to the Leads platform. Run it every hour.
var ADDRESS = "{address}";
var KEY = "{key}";

function main() {
  var zone = AdsApp.currentAccount().getTimeZone();
  var day = function (back) {
    return Utilities.formatDate(new Date(Date.now() - back * 86400000), zone, "yyyy-MM-dd");
  };
  var found = AdsApp.search(
    "SELECT campaign.id, campaign.name, campaign.status, ad_group.id, ad_group.name, ad_group.status, " +
    "segments.date, metrics.cost_micros, metrics.clicks, metrics.impressions, metrics.conversions " +
    "FROM ad_group WHERE segments.date BETWEEN '" + day(13) + "' AND '" + day(0) + "'");
  var rows = [];
  while (found.hasNext()) {
    var r = found.next();
    rows.push({
      campaign_id: r.campaign.id, campaign: r.campaign.name, campaign_status: r.campaign.status,
      ad_group_id: r.adGroup.id, ad_group: r.adGroup.name, ad_group_status: r.adGroup.status,
      date: r.segments.date, cost: r.metrics.costMicros / 1000000, clicks: r.metrics.clicks,
      impressions: r.metrics.impressions, leads: r.metrics.conversions
    });
    if (rows.length === 500) { send(rows); rows = []; }
  }
  if (rows.length) send(rows);
}

function send(rows) {
  UrlFetchApp.fetch(ADDRESS, {
    method: "post", contentType: "application/json", payload: JSON.stringify({ key: KEY, rows: rows })
  });
}"""


def missing(connection, item):
    secrets = connection.secrets
    return [
        field["label"]
        for field in item["fields"]
        if field.get("required") and not (secrets if field.get("secret") else connection.config).get(field["name"])
    ]


def state(connection, item, meta_ready):
    if item.get("later"):
        return "later", "Later"
    if not connection.enabled:
        return "off", "Not connected"
    if missing(connection, item):
        return "setup", "Details missing"
    if item.get("needs") == "meta" and not meta_ready:
        return "setup", "Needs Meta first"
    if connection.last_error_at and (not connection.last_ok_at or connection.last_error_at > connection.last_ok_at):
        return "error", "Needs attention"
    if connection.last_event_at or connection.last_ok_at:
        return "connected", "Connected"
    return "waiting", "Test it now" if item.get("can_test") else "Waiting for first lead"


def copyable(connection, key):
    """Addresses, keys and code the owner pastes into the other service."""
    root = settings.PUBLIC_URL
    if key == "meta":
        return [
            {"label": "Callback address", "value": f"{root}/api/in/meta"},
            {"label": "Verify token", "value": connection.hook_key},
        ]
    if key == "website":
        address = f"{root}/api/in/website/{connection.hook_key}"
        return [
            {"label": "Form address", "value": address},
            {"label": "Ready form for the website", "value": FORM_SNIPPET.replace("{address}", address), "code": True},
        ]
    if key == "google_ads":
        script = GOOGLE_SCRIPT.replace("{address}", f"{root}/api/in/google-ads-spend").replace("{key}", connection.hook_key)
        return [
            {"label": "Webhook address", "value": f"{root}/api/in/google-ads"},
            {"label": "Key", "value": connection.hook_key},
            {"label": "Script for spend", "value": script, "code": True},
        ]
    if key == "indiamart":
        return [{"label": "Push API address", "value": f"{root}/api/in/indiamart/{connection.hook_key}"}]
    return []


def card(connection, item, meta_ready):
    status, label = state(connection, item, meta_ready)
    secrets = connection.secrets
    return {
        "key": item["key"], "title": item["title"], "color": item["color"], "about": item["about"],
        "steps": item["steps"], "enabled": connection.enabled, "status": status, "status_label": label,
        "later": item.get("later", False), "can_test": item.get("can_test", False), "can_sync": item.get("can_sync", False),
        "fields": [
            {
                "name": field["name"], "label": field["label"], "help": field.get("help", ""),
                "secret": field.get("secret", False), "required": field.get("required", False),
                "value": "" if field.get("secret") else connection.config.get(field["name"], ""),
                "saved": hint(secrets.get(field["name"])) if field.get("secret") else "",
            }
            for field in item["fields"]
        ],
        "copy": copyable(connection, item["key"]),
        "last_event_at": connection.last_event_at, "last_ok_at": connection.last_ok_at,
        "error": connection.last_error if status == "error" else "",
        "public_address_ok": settings.PUBLIC_URL.startswith("https://"),
    }


def all_cards():
    saved = {item["key"]: Connection.get(item["key"]) for item in CATALOG}
    meta = saved["meta"]
    meta_ready = meta.enabled and not missing(meta, BY_KEY["meta"])
    return [card(saved[item["key"]], item, meta_ready) for item in CATALOG]
