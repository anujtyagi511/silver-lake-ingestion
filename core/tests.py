from datetime import datetime, timezone

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone as django_timezone
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from .models import (
    CareManager,
    Claim,
    ContactOutcome,
    GoldenMember,
    IngestionRun,
    MergeAudit,
    QuarantineRecord,
    SourceFeed,
    SourceRecord,
    Tenant,
    TenantMembership,
)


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


class ModelTests(TestCase):
    def setUp(self):
        self.tenant = Tenant.objects.create(slug="invented-alpha")
        self.other_tenant = Tenant.objects.create(slug="invented-beta")
        self.feed = SourceFeed.objects.create(tenant=self.tenant, slug="northstar", display_name="Northstar")
        self.other_feed = SourceFeed.objects.create(tenant=self.other_tenant, slug="northstar", display_name="Northstar")
        self.manager = CareManager.objects.create(tenant=self.tenant, name="Invented Manager A")
        self.other_manager = CareManager.objects.create(tenant=self.other_tenant, name="Invented Manager B")

    def member(self, tenant=None, feed=None, manager=None, mbr_id="invented-001"):
        return GoldenMember(
            tenant=tenant or self.tenant,
            source_feed=feed or self.feed,
            care_manager=manager or self.manager,
            mbr_id=mbr_id,
            first_name="Ada",
            last_name="Example",
            birth_year=1980,
            sex=GoldenMember.Sex.FEMALE,
            preferred_language="en",
            risk_tier=3,
            open_gaps=["EED"],
            contact_prefs={"do_not_contact": False, "phone": True, "sms": False},
            enrollment_status=GoldenMember.EnrollmentStatus.ACTIVE,
        )

    def test_feed_and_member_identity_are_tenant_scoped(self):
        same_id_other_tenant = self.member(tenant=self.other_tenant, feed=self.other_feed, manager=self.other_manager)
        same_id_other_tenant.save()
        self.member().save()
        with self.assertRaises(IntegrityError):
            self.member().save()

    def test_cross_tenant_relationships_fail_validation(self):
        member = self.member(feed=self.other_feed)
        with self.assertRaises(ValidationError):
            member.full_clean()

        run = IngestionRun(tenant=self.tenant, source_feed=self.other_feed)
        with self.assertRaises(ValidationError):
            run.full_clean()

    def test_membership_manager_must_match_tenant(self):
        user = User.objects.create_user(username="invented-user", password="invented-password")
        membership = TenantMembership(user=user, tenant=self.tenant, role=TenantMembership.Role.CARE_MANAGER, care_manager=self.other_manager)
        with self.assertRaises(ValidationError):
            membership.full_clean()

    def test_nullable_contact_projection_and_timezone_aware_outcomes(self):
        member = self.member()
        member.last_contact_at = None
        member.last_contact_outcome = None
        member.save()
        self.assertIsNone(GoldenMember.objects.get(pk=member.pk).last_contact_at)
        member = GoldenMember.objects.get(pk=member.pk)

        occurred_at = datetime(2026, 1, 2, 12, 30, tzinfo=timezone.utc)
        outcome = ContactOutcome.objects.create(
            tenant=self.tenant,
            member=member,
            occurred_at=occurred_at,
            outcome=GoldenMember.ContactOutcome.REACHED,
            event_key="event-invented-001",
            idempotency_key="request-invented-001",
            payload_fingerprint="a" * 64,
        )
        self.assertTrue(django_timezone.is_aware(outcome.occurred_at))

    def test_idempotency_and_fingerprint_constraints(self):
        member = self.member()
        member.save()
        ContactOutcome.objects.create(
            tenant=self.tenant, member=member, occurred_at=django_timezone.now(),
            outcome=GoldenMember.ContactOutcome.REACHED, event_key="event-invented-002",
            idempotency_key="request-invented-002", payload_fingerprint="b" * 64,
        )
        with self.assertRaises(IntegrityError):
            ContactOutcome.objects.create(
                tenant=self.tenant, member=member, occurred_at=django_timezone.now(),
                outcome=GoldenMember.ContactOutcome.REACHED, event_key="event-invented-003",
                idempotency_key="request-invented-002", payload_fingerprint="c" * 64,
            )

    def test_claim_can_be_unmatched_but_cannot_cross_tenant(self):
        claim = Claim.objects.create(
            tenant=self.tenant, source_feed=self.feed, source_mbr_id="invented-missing",
            code="FLU", note="invented note", received_date=datetime(2026, 1, 3).date(),
            service_date=datetime(2025, 12, 1).date(), fingerprint="d" * 64,
        )
        self.assertIsNone(claim.member_id)
        claim.source_feed = self.other_feed
        with self.assertRaises(ValidationError):
            claim.full_clean()

    def test_provenance_source_record_audit_and_quarantine_relationships(self):
        member = self.member()
        member.field_provenance = {"risk_tier": {"source": "northstar", "fingerprint": "e" * 64}}
        member.save()
        run = IngestionRun.objects.create(tenant=self.tenant, source_feed=self.feed)
        source_record = SourceRecord.objects.create(
            tenant=self.tenant, source_feed=self.feed, ingestion_run=run,
            record_type=SourceRecord.RecordType.MEMBER, fingerprint="f" * 64,
            payload={"mbr_id": "invented-001"},
        )
        audit = MergeAudit.objects.create(
            tenant=self.tenant, member=member, source_record=source_record,
            decision_key="decision-invented-001", changed_fields={"risk_tier": 3}, reason="initial import",
        )
        quarantine = QuarantineRecord.objects.create(
            tenant=self.tenant, ingestion_run=run, source_feed=self.feed,
            record_type="member", reason_code="invalid_field", safe_reference="row-invented-001",
            payload={"safe": True},
        )
        self.assertEqual(audit.member_id, member.pk)
        self.assertEqual(quarantine.ingestion_run_id, run.pk)
