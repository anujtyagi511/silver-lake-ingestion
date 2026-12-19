from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.db import connection
from django.db import IntegrityError
from django.test import TestCase, TransactionTestCase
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
from .services.ingestion import ingest_payload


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


class IngestionServiceTests(TestCase):
    def setUp(self):
        self.tenant = Tenant.objects.create(slug="ingest-alpha")
        self.other_tenant = Tenant.objects.create(slug="ingest-beta")
        self.feed = SourceFeed.objects.create(tenant=self.tenant, slug="northstar", display_name="Northstar")
        self.other_feed = SourceFeed.objects.create(tenant=self.other_tenant, slug="northstar", display_name="Northstar")

    def member_row(self, *, mbr_id="invented-100", contact_at="2026-01-02T12:00:00-05:00", outcome="reached", phone="5550001000"):
        return {
            "mbr_id": mbr_id, "first_name": "Invented", "last_name": "Member", "birth_year": 1985,
            "sex": "F", "phone": phone, "preferred_language": "en", "risk_tier": 4,
            "open_gaps": ["EED"], "care_manager": "Invented Manager", "last_contact_at": contact_at,
            "last_contact_outcome": outcome, "contact_prefs": {"do_not_contact": False, "phone": True, "sms": False},
            "enrollment_status": "active",
        }

    def member_envelope(self, rows):
        return {"snapshot_date": "2026-01-02", "page": 1, "page_size": len(rows), "total_pages": 1, "next_page": None, "data": rows}

    def claim_envelope(self, rows):
        return {"data": rows}

    def test_replay_does_not_duplicate_member_or_historical_outcome(self):
        payload = self.member_envelope([self.member_row()])
        first = ingest_payload(tenant=self.tenant, source=self.feed, record_type=SourceRecord.RecordType.MEMBER, payload=payload)
        second = ingest_payload(tenant=self.tenant, source=self.feed, record_type=SourceRecord.RecordType.MEMBER, payload=payload)
        self.assertEqual(first.quarantined, 0)
        self.assertEqual(second.duplicate, 1)
        self.assertEqual(GoldenMember.objects.count(), 1)
        self.assertEqual(ContactOutcome.objects.count(), 1)
        self.assertEqual(SourceRecord.objects.count(), 1)

    def test_utc_ordering_and_null_contact_preservation(self):
        first = ingest_payload(
            tenant=self.tenant, source=self.feed, record_type=SourceRecord.RecordType.MEMBER,
            payload=self.member_envelope([self.member_row(contact_at="2026-01-02T12:00:00-05:00")]),
        )
        self.assertEqual(first.quarantined, 0)
        older_null = self.member_row(contact_at=None, outcome=None, phone="5550002000")
        older_null["first_name"] = "Changed But Older"
        ingest_payload(tenant=self.tenant, source=self.feed, record_type=SourceRecord.RecordType.MEMBER, payload=self.member_envelope([older_null]))
        member = GoldenMember.objects.get(tenant=self.tenant, mbr_id="invented-100")
        self.assertEqual(member.last_contact_at.isoformat(), "2026-01-02T17:00:00+00:00")
        self.assertEqual(member.last_contact_outcome, "reached")

    def test_invalid_row_is_quarantined_and_valid_neighbor_is_applied(self):
        invalid = self.member_row(mbr_id="invented-invalid")
        invalid["risk_tier"] = 9
        result = ingest_payload(
            tenant=self.tenant, source=self.feed, record_type=SourceRecord.RecordType.MEMBER,
            payload=self.member_envelope([invalid, self.member_row(mbr_id="invented-valid")]),
        )
        self.assertEqual(result.received, 2)
        self.assertEqual(result.quarantined, 1)
        self.assertEqual(GoldenMember.objects.filter(tenant=self.tenant).count(), 1)
        self.assertEqual(QuarantineRecord.objects.filter(tenant=self.tenant).count(), 1)

    def test_claim_replay_is_idempotent_and_unknown_member_is_quarantined(self):
        claim = {"mbr_id": "invented-missing", "code": "FLU", "note": "invented", "received_date": "2026-01-03", "service_date": "2025-12-01"}
        first = ingest_payload(tenant=self.tenant, source=self.feed, record_type=SourceRecord.RecordType.CLAIM, payload=self.claim_envelope([claim]))
        second = ingest_payload(tenant=self.tenant, source=self.feed, record_type=SourceRecord.RecordType.CLAIM, payload=self.claim_envelope([claim]))
        self.assertEqual(first.quarantined, 1)
        self.assertEqual(second.duplicate, 1)
        self.assertEqual(Claim.objects.count(), 1)

    def test_conflicting_opt_out_stays_blocked_and_is_audited(self):
        first = self.member_row(contact_at="2026-01-02T12:00:00+00:00")
        ingest_payload(tenant=self.tenant, source=self.feed, record_type=SourceRecord.RecordType.MEMBER, payload=self.member_envelope([first]))
        conflicting = self.member_row(contact_at="2026-01-03T12:00:00+00:00")
        conflicting["contact_prefs"]["do_not_contact"] = True
        ingest_payload(tenant=self.tenant, source=self.feed, record_type=SourceRecord.RecordType.MEMBER, payload=self.member_envelope([conflicting]))
        member = GoldenMember.objects.get(tenant=self.tenant, mbr_id="invented-100")
        self.assertTrue(member.contact_prefs["do_not_contact"])
        self.assertEqual(member.field_provenance["contact_prefs"]["resolution"], "pending")
        self.assertTrue(any("contact_prefs.do_not_contact" in str(audit.changed_fields) for audit in MergeAudit.objects.filter(member=member)))

    def test_same_identity_isolated_by_tenant(self):
        payload = self.member_envelope([self.member_row(mbr_id="shared-id")])
        ingest_payload(tenant=self.tenant, source=self.feed, record_type=SourceRecord.RecordType.MEMBER, payload=payload)
        ingest_payload(tenant=self.other_tenant, source=self.other_feed, record_type=SourceRecord.RecordType.MEMBER, payload=payload)
        self.assertEqual(GoldenMember.objects.filter(mbr_id="shared-id").count(), 2)

    def test_ingest_api_requires_operator_membership(self):
        user = User.objects.create_user(username="ingest-operator", password="invented-password")
        token = Token.objects.create(user=user)
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Token {token.key}")
        response = client.post(reverse("ingest"), {"record_type": "member", "source": "northstar", "envelope": self.member_envelope([self.member_row()])}, format="json")
        self.assertEqual(response.status_code, 403)
        TenantMembership.objects.create(user=user, tenant=self.tenant, role=TenantMembership.Role.OPERATOR)
        response = client.post(reverse("ingest"), {"record_type": "member", "source": "northstar", "envelope": self.member_envelope([self.member_row()])}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["received"], 1)

    def test_record_failure_rolls_back_source_and_member_write(self):
        payload = self.member_envelope([self.member_row()])
        with patch("core.services.ingestion._apply_member", side_effect=RuntimeError("synthetic failure")):
            result = ingest_payload(tenant=self.tenant, source=self.feed, record_type=SourceRecord.RecordType.MEMBER, payload=payload)
        self.assertEqual(result.quarantined, 1)
        self.assertEqual(SourceRecord.objects.filter(tenant=self.tenant).count(), 0)
        self.assertEqual(GoldenMember.objects.filter(tenant=self.tenant).count(), 0)


class IngestionConcurrencyTests(TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        self.tenant = Tenant.objects.create(slug="ingest-concurrency")
        self.feed = SourceFeed.objects.create(tenant=self.tenant, slug="northstar", display_name="Northstar")

    def test_concurrent_same_record_creates_one_identity(self):
        row = {
            "mbr_id": "invented-concurrent", "first_name": "Invented", "last_name": "Concurrent", "birth_year": 1985,
            "sex": "F", "phone": "5550001000", "preferred_language": "en", "risk_tier": 4,
            "open_gaps": ["EED"], "care_manager": "Invented Concurrent Manager", "last_contact_at": None,
            "last_contact_outcome": None, "contact_prefs": {"do_not_contact": False, "phone": True, "sms": False},
            "enrollment_status": "active",
        }
        payload = {"snapshot_date": "2026-01-02", "page": 1, "page_size": 1, "total_pages": 1, "next_page": None, "data": [row]}

        def ingest_once(_):
            try:
                return ingest_payload(tenant=self.tenant, source=self.feed, record_type=SourceRecord.RecordType.MEMBER, payload=payload)
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(ingest_once, range(2)))
        self.assertEqual(GoldenMember.objects.filter(tenant=self.tenant).count(), 1)
        self.assertEqual(SourceRecord.objects.filter(tenant=self.tenant).count(), 1)
        self.assertEqual(sum(result.duplicate for result in results), 1)
