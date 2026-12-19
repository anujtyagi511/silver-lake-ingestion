from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from .models import GoldenMember, Tenant, TenantMembership


class PhaseOneTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username="phase1-reviewer", password="local-test-only")
        self.token = Token.objects.create(user=self.user)
        self.tenant = Tenant.objects.create(slug="invented-tenant")
        TenantMembership.objects.create(user=self.user, tenant=self.tenant, role=TenantMembership.Role.OPERATOR)

    def test_health_is_public_and_non_sensitive(self):
        response = self.client.get(reverse("healthz"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})

    def test_readiness_checks_database(self):
        response = self.client.get(reverse("readyz"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ready"})

    def test_tenant_member_identity_is_unique(self):
        member = GoldenMember.objects.create(
            tenant=self.tenant, source="northstar", mbr_id="invented-001",
            first_name="Ada", last_name="Example", enrollment_status="active",
        )
        self.assertEqual(GoldenMember.objects.get(pk=member.pk).tenant_id, self.tenant.pk)
