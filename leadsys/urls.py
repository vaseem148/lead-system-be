from django.db import connection
from django.http import JsonResponse
from django.urls import path

from accounts import views as accounts
from ads import views as ads
from connections import hooks, mcp
from connections import views as connections
from leads import views as leads


def health(request):
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1")
    return JsonResponse({"ok": True})


urlpatterns = [
    path("api/health", health),
    path("api/session", accounts.Session.as_view()),
    path("api/password", accounts.Password.as_view()),
    path("api/team", accounts.Team.as_view()),
    path("api/people", accounts.People.as_view()),
    path("api/people/<int:pk>", accounts.Person.as_view()),
    path("api/roles", accounts.Roles.as_view()),
    path("api/roles/<int:pk>", accounts.OneRole.as_view()),
    path("api/pulse", leads.Pulse.as_view()),
    path("api/notifications", leads.Notifications.as_view()),
    path("api/leads", leads.Leads.as_view()),
    path("api/leads/board", leads.Board.as_view()),
    path("api/leads/bulk", leads.Bulk.as_view()),
    path("api/leads/<int:pk>", leads.LeadDetail.as_view()),
    path("api/leads/<int:pk>/notes", leads.Notes.as_view()),
    path("api/leads/<int:pk>/outcome", leads.Outcome.as_view()),
    path("api/leads/<int:pk>/contact", leads.Contact.as_view()),
    path("api/exports", leads.Exports.as_view()),
    path("api/exports/preview", leads.ExportPreview.as_view()),
    path("api/exports/redeem", leads.Redeem.as_view()),
    path("api/rules", leads.Rules.as_view()),
    path("api/sample-data", leads.SampleData.as_view()),
    path("api/campaigns", ads.Report.as_view()),
    path("api/campaigns/status", ads.AdStatus.as_view()),
    path("api/changes", ads.Changes.as_view()),
    path("api/changes/<int:pk>", ads.Decide.as_view()),
    path("api/connections", connections.Connections.as_view()),
    path("api/connections/<slug:key>", connections.OneConnection.as_view()),
    path("api/connections/<slug:key>/test", connections.TestConnection.as_view()),
    path("api/connections/<slug:key>/sync", connections.SyncNow.as_view()),
    path("api/deliveries/<int:pk>", connections.ReleaseEvent.as_view()),
    path("api/claude-keys", connections.ClaudeKeys.as_view()),
    path("api/claude-keys/<int:pk>", connections.RevokeClaudeKey.as_view()),
    # From outside
    path("api/in/meta", hooks.MetaHook.as_view()),
    path("api/in/website/<str:key>", hooks.WebsiteHook.as_view()),
    path("api/in/google-ads", hooks.GoogleAdsHook.as_view()),
    path("api/in/google-ads-spend", hooks.GoogleAdsSpend.as_view()),
    path("api/in/indiamart/<str:key>", hooks.IndiaMartHook.as_view()),
    path("mcp", mcp.Mcp.as_view()),
]
