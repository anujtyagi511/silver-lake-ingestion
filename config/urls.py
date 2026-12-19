from django.urls import path
from rest_framework.authtoken import views as token_views

from core.views import HealthView, ProtectedPingView, ReadinessView


urlpatterns = [
    path("healthz", HealthView.as_view(), name="healthz"),
    path("readyz", ReadinessView.as_view(), name="readyz"),
    path("api/token/", token_views.obtain_auth_token, name="api-token"),
    path("api/v1/ping/", ProtectedPingView.as_view(), name="protected-ping"),
]
