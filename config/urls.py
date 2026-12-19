from django.urls import path
from rest_framework.authtoken import views as token_views

from core.views import HealthView, IngestView, MemberLookupView, MemberSearchView, OutcomeView, OutreachExportView, ProtectedPingView, ReadinessView, StatusView, WorklistView


urlpatterns = [
    path("healthz", HealthView.as_view(), name="healthz"),
    path("readyz", ReadinessView.as_view(), name="readyz"),
    path("status/", StatusView.as_view(), name="status"),
    path("api/token/", token_views.obtain_auth_token, name="api-token"),
    path("api/v1/ping/", ProtectedPingView.as_view(), name="protected-ping"),
    path("api/v1/ingest/", IngestView.as_view(), name="ingest"),
    path("api/v1/members/lookup/", MemberLookupView.as_view(), name="member-lookup"),
    path("api/v1/members/search/", MemberSearchView.as_view(), name="member-search"),
    path("api/v1/worklist/", WorklistView.as_view(), name="worklist"),
    path("api/v1/outcomes/", OutcomeView.as_view(), name="outcome"),
    path("api/v1/outreach/export/", OutreachExportView.as_view(), name="outreach-export"),
]
