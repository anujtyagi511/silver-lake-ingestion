from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient


class PhaseOneTests(TestCase):
    def setUp(self):
        self.client = APIClient()

    def test_health_is_public_and_non_sensitive(self):
        response = self.client.get(reverse("healthz"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})

    def test_readiness_checks_database(self):
        response = self.client.get(reverse("readyz"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ready"})

    def test_unknown_api_route_is_not_publicly_available(self):
        response = self.client.get("/api/v1/not-implemented/")
        self.assertEqual(response.status_code, 404)

    def test_api_is_deny_by_default_and_token_authenticates(self):
        denied = self.client.get(reverse("protected-ping"))
        self.assertEqual(denied.status_code, 401)

        user = User.objects.create_user(username="phase1-user", password="invented-test-password")
        token = Token.objects.create(user=user)
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {token.key}")
        allowed = self.client.get(reverse("protected-ping"))
        self.assertEqual(allowed.status_code, 200)
        self.assertEqual(allowed.json(), {"status": "ok"})
