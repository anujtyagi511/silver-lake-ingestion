from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.db import connection
from django.db import IntegrityError
from django.test import TestCase, TransactionTestCase, override_settings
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
    OutreachExportEvent,
)
from .services.ingestion import ingest_payload
from .services.export import bootstrap_export_events, priority_for, record_export_change
from .services.retirement import retire_merged_member
from .services.worklist import prioritized_members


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

    def test_status_requires_operator_and_returns_aggregate_counts_only(self):
        denied = self.client.get(reverse("status"))
        self.assertEqual(denied.status_code, 401)
        tenant = Tenant.objects.create(slug="status-alpha")
        source = SourceFeed.objects.create(tenant=tenant, slug="northstar", display_name="Northstar")
        manager = CareManager.objects.create(tenant=tenant, name="Status Manager")
        user = User.objects.create_user(username="status-operator", password="invented-password")
        TenantMembership.objects.create(user=user, tenant=tenant, role=TenantMembership.Role.OPERATOR)
        Token.objects.create(user=user)
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {Token.objects.get(user=user).key}")
        IngestionRun.objects.create(tenant=tenant, source_feed=source, status=IngestionRun.Status.COMPLETED)
        GoldenMember.objects.create(
            tenant=tenant, source_feed=source, care_manager=manager, mbr_id="status-member",
            first_name="Invented", last_name="Status", birth_year=1980, sex="F", phone="5550009999",
            preferred_language="en", risk_tier=2, open_gaps=["EED"],
            contact_prefs={"do_not_contact": False, "phone": True, "sms": False}, enrollment_status="active",
        )
        response = self.client.get(reverse("status"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Cache-Control"], "no-store")
        payload = response.json()
        self.assertEqual(set(payload), {"counts", "last_ingestion"})
        self.assertEqual(set(payload["counts"]), {
            "members", "care_managers", "claims", "outcomes", "eligible_worklist_members",
            "ingestion_runs", "quarantine_records",
        })
        self.assertEqual(payload["counts"]["members"], 1)
        self.assertEqual(payload["counts"]["eligible_worklist_members"], 1)
        self.assertEqual(payload["last_ingestion"]["status"], "completed")
        self.assertNotIn("status-member", response.content.decode())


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
        actor = User.objects.create_user(username="timezone-outcome-actor", password="invented-password")

        occurred_at = datetime(2026, 1, 2, 12, 30, tzinfo=timezone.utc)
        outcome = ContactOutcome.objects.create(
            tenant=self.tenant,
            member=member,
            occurred_at=occurred_at,
            outcome=GoldenMember.ContactOutcome.REACHED,
            event_key="event-invented-001",
            idempotency_key="request-invented-001",
            payload_fingerprint="a" * 64,
            actor=actor,
        )
        self.assertTrue(django_timezone.is_aware(outcome.occurred_at))

    def test_idempotency_and_fingerprint_constraints(self):
        member = self.member()
        member.save()
        actor = User.objects.create_user(username="outcome-actor", password="invented-password")
        ContactOutcome.objects.create(
            tenant=self.tenant, member=member, occurred_at=django_timezone.now(),
            outcome=GoldenMember.ContactOutcome.REACHED, event_key="event-invented-002",
            idempotency_key="request-invented-002", payload_fingerprint="b" * 64, actor=actor,
        )
        with self.assertRaises(IntegrityError):
            ContactOutcome.objects.create(
                tenant=self.tenant, member=member, occurred_at=django_timezone.now(),
                outcome=GoldenMember.ContactOutcome.REACHED, event_key="event-invented-003",
                idempotency_key="request-invented-002", payload_fingerprint="c" * 64, actor=actor,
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


class MemberApiTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.tenant = Tenant.objects.create(slug="api-alpha")
        self.other_tenant = Tenant.objects.create(slug="api-beta")
        self.feed = SourceFeed.objects.create(tenant=self.tenant, slug="northstar", display_name="Northstar")
        self.other_feed = SourceFeed.objects.create(tenant=self.other_tenant, slug="northstar", display_name="Northstar")
        self.manager_a = CareManager.objects.create(tenant=self.tenant, name="Manager A")
        self.manager_b = CareManager.objects.create(tenant=self.tenant, name="Manager B")
        self.other_manager = CareManager.objects.create(tenant=self.other_tenant, name="Manager Other")
        self.operator = User.objects.create_user(username="api-operator", password="invented-password")
        TenantMembership.objects.create(user=self.operator, tenant=self.tenant, role=TenantMembership.Role.OPERATOR)
        self.care_user = User.objects.create_user(username="api-care", password="invented-password")
        TenantMembership.objects.create(user=self.care_user, tenant=self.tenant, role=TenantMembership.Role.CARE_MANAGER, care_manager=self.manager_a)
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {Token.objects.create(user=self.operator).key}")

    def make_member(self, *, tenant=None, feed=None, manager=None, mbr_id="api-member-001", status="active", prefs=None, phone="5550001111", outcome=None):
        return GoldenMember.objects.create(
            tenant=tenant or self.tenant,
            source_feed=feed or self.feed,
            care_manager=manager or self.manager_a,
            mbr_id=mbr_id,
            first_name="Invented",
            last_name="Response",
            birth_year=1984,
            sex="F",
            phone=phone,
            preferred_language="en",
            risk_tier=3,
            open_gaps=["EED"],
            last_contact_at=django_timezone.now() if outcome else None,
            last_contact_outcome=outcome,
            contact_prefs=prefs or {"do_not_contact": False, "phone": True, "sms": False},
            enrollment_status=status,
        )

    def authenticate_care_manager(self):
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {Token.objects.create(user=self.care_user).key}")

    def test_authorized_lookup_has_allowlist_eligibility_and_no_store(self):
        self.make_member()
        response = self.client.post(reverse("member-lookup"), {"mbr_id": "api-member-001"}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Cache-Control"], "no-store")
        payload = response.json()
        self.assertEqual(set(payload), {
            "mbr_id", "source", "first_name", "last_name", "birth_year", "sex", "phone",
            "preferred_language", "risk_tier", "open_gaps", "care_manager", "last_contact_at",
            "last_contact_outcome", "enrollment_status", "contact_eligibility",
        })
        self.assertNotIn("payload", payload)
        self.assertNotIn("fingerprint", payload)
        self.assertNotIn("field_provenance", payload)
        self.assertTrue(payload["contact_eligibility"]["eligible_for_outreach"])

    def test_unknown_and_cross_tenant_lookup_are_scoped_not_found(self):
        self.make_member(tenant=self.other_tenant, feed=self.other_feed, manager=self.other_manager, mbr_id="other-tenant-member")
        for mbr_id in ("missing-member", "other-tenant-member"):
            response = self.client.post(reverse("member-lookup"), {"mbr_id": mbr_id}, format="json")
            self.assertEqual(response.status_code, 404)
            self.assertEqual(response.json(), {"error": "member_not_found"})
            self.assertNotIn("other-tenant-member", response.content.decode())

    def test_care_manager_cannot_access_another_manager(self):
        self.make_member(manager=self.manager_b, mbr_id="manager-b-member")
        self.authenticate_care_manager()
        lookup = self.client.post(reverse("member-lookup"), {"mbr_id": "manager-b-member"}, format="json")
        self.assertEqual(lookup.status_code, 404)
        search = self.client.post(reverse("member-search"), {"care_manager": "Manager B"}, format="json")
        self.assertEqual(search.status_code, 403)
        self.assertEqual(search.json(), {"error": "care_manager_scope_forbidden"})

    def test_search_filters_and_paginates_deterministically(self):
        self.make_member()
        self.make_member(mbr_id="api-member-002")
        self.make_member(manager=self.manager_b, mbr_id="api-member-003")
        response = self.client.post(reverse("member-search"), {"care_manager": "Manager A", "page": 1, "page_size": 1}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Cache-Control"], "no-store")
        payload = response.json()
        self.assertEqual(payload["count"], 2)
        self.assertEqual(payload["page"], 1)
        self.assertEqual(payload["page_size"], 1)
        self.assertEqual(len(payload["results"]), 1)
        self.assertEqual(payload["results"][0]["mbr_id"], "api-member-001")
        self.assertEqual(set(payload["results"][0]), set(response.json()["results"][0]))
        invalid = self.client.post(reverse("member-search"), {"page_size": 101}, format="json")
        self.assertEqual(invalid.status_code, 400)
        self.assertEqual(invalid.json(), {"error": "invalid_request"})

    def test_eligibility_reasons_cover_safety_blocks(self):
        cases = [
            ("blocked-optout", "active", {"do_not_contact": True, "phone": True, "sms": False}, "5550001", None, "do_not_contact"),
            ("blocked-deceased", "deceased", {"do_not_contact": False, "phone": True, "sms": False}, "5550002", None, "deceased"),
            ("blocked-pending", "pending", {"do_not_contact": False, "phone": True, "sms": False}, "5550003", None, "pending_enrollment"),
            ("blocked-phone", "active", {"do_not_contact": False, "phone": True, "sms": False}, "", None, "missing_phone"),
            ("blocked-wrong-number", "active", {"do_not_contact": False, "phone": True, "sms": False}, "5550004", "wrong_number", "wrong_number_unverified"),
        ]
        for mbr_id, status, prefs, phone, outcome, reason in cases:
            self.make_member(mbr_id=mbr_id, status=status, prefs=prefs, phone=phone, outcome=outcome)
            response = self.client.post(reverse("member-lookup"), {"mbr_id": mbr_id}, format="json")
            self.assertEqual(response.status_code, 200)
            eligibility = response.json()["contact_eligibility"]
            self.assertFalse(eligibility["eligible_for_outreach"])
            self.assertIn(reason, eligibility["blocking_reasons"])

    def test_unauthenticated_access_is_denied_and_errors_are_sanitized(self):
        self.client.force_authenticate(user=None)
        response = self.client.post(reverse("member-lookup"), {"mbr_id": "secret-sentinel"}, format="json")
        self.assertEqual(response.status_code, 401)
        self.assertNotIn("secret-sentinel", response.content.decode())


class WorklistApiTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.tenant = Tenant.objects.create(slug="worklist-alpha")
        self.other_tenant = Tenant.objects.create(slug="worklist-beta")
        self.feed = SourceFeed.objects.create(tenant=self.tenant, slug="northstar", display_name="Northstar")
        self.other_feed = SourceFeed.objects.create(tenant=self.other_tenant, slug="northstar", display_name="Northstar")
        self.manager_a = CareManager.objects.create(tenant=self.tenant, name="Worklist Manager A")
        self.manager_b = CareManager.objects.create(tenant=self.tenant, name="Worklist Manager B")
        self.other_manager = CareManager.objects.create(tenant=self.other_tenant, name="Worklist Manager Other")
        user = User.objects.create_user(username="worklist-operator", password="invented-password")
        TenantMembership.objects.create(user=user, tenant=self.tenant, role=TenantMembership.Role.OPERATOR)
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {Token.objects.create(user=user).key}")

    def make_member(self, *, mbr_id, manager=None, tenant=None, feed=None, risk=3, gaps=None, contact_at=None, status="active", prefs=None, phone="5550002222", outcome=None):
        return GoldenMember.objects.create(
            tenant=tenant or self.tenant,
            source_feed=feed or self.feed,
            care_manager=manager or self.manager_a,
            mbr_id=mbr_id,
            first_name="Invented",
            last_name="Worklist",
            birth_year=1982,
            sex="F",
            phone=phone,
            preferred_language="en",
            risk_tier=risk,
            open_gaps=gaps if gaps is not None else ["EED"],
            last_contact_at=contact_at,
            last_contact_outcome=outcome,
            contact_prefs=prefs or {"do_not_contact": False, "phone": True, "sms": False},
            enrollment_status=status,
        )

    def post_worklist(self, body=None):
        return self.client.post(reverse("worklist"), body or {"care_manager": "Worklist Manager A", "page": 1, "page_size": 100}, format="json")

    def test_priority_risk_gap_never_contacted_oldest_and_stable_tie(self):
        now = django_timezone.now()
        self.make_member(mbr_id="priority-gap", risk=4, gaps=["EED", "BCS-E"], contact_at=now)
        self.make_member(mbr_id="priority-never", risk=4, gaps=["EED"], contact_at=None)
        self.make_member(mbr_id="priority-old", risk=4, gaps=["EED"], contact_at=now - timedelta(days=30))
        self.make_member(mbr_id="priority-low-risk", risk=3, gaps=["EED", "BCS-E"], contact_at=None)
        response = self.post_worklist()
        self.assertEqual(response.status_code, 200)
        self.assertEqual([row["mbr_id"] for row in response.json()["results"]], [
            "priority-gap", "priority-never", "priority-old", "priority-low-risk",
        ])

    def test_equal_priority_uses_stable_member_id(self):
        self.make_member(mbr_id="tie-b", risk=2, gaps=["EED"], contact_at=None)
        self.make_member(mbr_id="tie-a", risk=2, gaps=["EED"], contact_at=None)
        response = self.post_worklist()
        self.assertEqual([row["mbr_id"] for row in response.json()["results"]], ["tie-a", "tie-b"])

    def test_ineligible_and_no_gap_members_are_excluded(self):
        self.make_member(mbr_id="eligible", risk=3)
        self.make_member(mbr_id="optout", prefs={"do_not_contact": True, "phone": True, "sms": False})
        self.make_member(mbr_id="pending", status="pending")
        self.make_member(mbr_id="deceased", status="deceased")
        self.make_member(mbr_id="blank-phone", phone="")
        self.make_member(mbr_id="wrong-number", outcome="wrong_number")
        self.make_member(mbr_id="no-gap", gaps=[])
        response = self.post_worklist()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["count"], 1)
        self.assertEqual(response.json()["results"][0]["mbr_id"], "eligible")

    def test_pagination_happens_after_eligibility_filtering(self):
        self.make_member(mbr_id="aaa-ineligible", prefs={"do_not_contact": True, "phone": True, "sms": False})
        self.make_member(mbr_id="zzz-eligible")
        response = self.post_worklist({"care_manager": "Worklist Manager A", "page": 1, "page_size": 1})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["count"], 1)
        self.assertEqual(response.json()["results"][0]["mbr_id"], "zzz-eligible")

    def test_scope_cache_header_allowlist_and_tenant_isolation(self):
        self.make_member(mbr_id="tenant-member")
        self.make_member(tenant=self.other_tenant, feed=self.other_feed, manager=self.other_manager, mbr_id="other-tenant-member")
        self.make_member(manager=self.manager_b, mbr_id="manager-b-member")
        response = self.post_worklist()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Cache-Control"], "no-store")
        payload = response.json()
        self.assertNotIn("payload", str(payload))
        self.assertNotIn("fingerprint", str(payload))
        self.assertEqual([row["mbr_id"] for row in payload["results"]], ["tenant-member"])

    def test_worklist_returns_allowed_channels_and_rejects_bad_pagination(self):
        self.make_member(mbr_id="channel-member", prefs={"do_not_contact": False, "phone": True, "sms": True})
        response = self.post_worklist({"page": 1, "page_size": 100})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["results"][0]["allowed_channels"], ["phone", "sms"])
        invalid = self.post_worklist({"page": 0, "page_size": 100})
        self.assertEqual(invalid.status_code, 400)
        self.assertEqual(invalid.json(), {"error": "invalid_request"})


class OutcomeApiTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.tenant = Tenant.objects.create(slug="outcome-alpha")
        self.other_tenant = Tenant.objects.create(slug="outcome-beta")
        self.feed = SourceFeed.objects.create(tenant=self.tenant, slug="northstar", display_name="Northstar")
        self.other_feed = SourceFeed.objects.create(tenant=self.other_tenant, slug="northstar", display_name="Northstar")
        self.manager = CareManager.objects.create(tenant=self.tenant, name="Outcome Manager")
        self.other_manager = CareManager.objects.create(tenant=self.tenant, name="Other Outcome Manager")
        self.other_tenant_manager = CareManager.objects.create(tenant=self.other_tenant, name="Other Tenant Manager")
        self.user = User.objects.create_user(username="outcome-user", password="invented-password")
        TenantMembership.objects.create(user=self.user, tenant=self.tenant, role=TenantMembership.Role.CARE_MANAGER, care_manager=self.manager)
        self.token = Token.objects.create(user=self.user)
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {self.token.key}")
        self.member = GoldenMember.objects.create(
            tenant=self.tenant, source_feed=self.feed, care_manager=self.manager, mbr_id="outcome-member",
            first_name="Invented", last_name="Outcome", birth_year=1980, sex="F", phone="5550003333",
            preferred_language="en", risk_tier=3, open_gaps=["EED"],
            contact_prefs={"do_not_contact": False, "phone": True, "sms": False}, enrollment_status="active",
        )

    def post_outcome(self, *, key="outcome-key-1", occurred_at="2026-01-05T12:00:00-05:00", outcome="reached", channel="phone", client=None, mbr_id="outcome-member", source="northstar"):
        client = client or self.client
        payload = {"mbr_id": mbr_id, "source": source, "outcome": outcome, "occurred_at": occurred_at, "channel": channel}
        return client.post(reverse("outcome"), payload, format="json", HTTP_IDEMPOTENCY_KEY=key)

    def test_success_persists_projection_provenance_audit_and_no_gap_closure(self):
        response = self.post_outcome()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Cache-Control"], "no-store")
        payload = response.json()
        self.assertEqual(payload["status"], "created")
        self.assertEqual(ContactOutcome.objects.count(), 1)
        self.assertEqual(str(ContactOutcome.objects.get().pk), payload["id"])
        member = GoldenMember.objects.get(pk=self.member.pk)
        self.assertEqual(member.last_contact_outcome, "reached")
        self.assertEqual(member.last_contact_at.isoformat(), "2026-01-05T17:00:00+00:00")
        self.assertEqual(member.open_gaps, ["EED"])
        self.assertTrue(member.field_provenance["last_contact_at"]["source"] == "local")
        self.assertEqual(MergeAudit.objects.filter(member=member).count(), 1)

    def test_same_key_same_payload_replays_and_conflicting_payload_is_409(self):
        first = self.post_outcome()
        replay = self.post_outcome()
        conflict = self.post_outcome(outcome="no_answer")
        self.assertEqual(first.json()["status"], "created")
        self.assertEqual(replay.json()["status"], "replayed")
        self.assertEqual(first.json()["id"], replay.json()["id"])
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(conflict.json(), {"error": "idempotency_key_conflict"})
        self.assertEqual(ContactOutcome.objects.count(), 1)

    def test_distinct_late_and_equal_timestamp_events_are_preserved(self):
        self.assertEqual(self.post_outcome(key="newer", occurred_at="2026-01-05T12:00:00+00:00").status_code, 200)
        self.assertEqual(self.post_outcome(key="older", occurred_at="2026-01-04T12:00:00+00:00", outcome="voicemail").status_code, 200)
        self.assertEqual(self.post_outcome(key="equal", occurred_at="2026-01-05T12:00:00+00:00", outcome="no_answer").status_code, 200)
        self.assertEqual(ContactOutcome.objects.count(), 3)
        self.assertEqual(GoldenMember.objects.get(pk=self.member.pk).last_contact_at.isoformat(), "2026-01-05T12:00:00+00:00")

    def test_replay_is_acknowledged_after_member_becomes_ineligible(self):
        first = self.post_outcome()
        self.assertEqual(first.status_code, 200)
        self.member.contact_prefs = {"do_not_contact": True, "phone": True, "sms": False}
        self.member.save()
        replay = self.post_outcome()
        self.assertEqual(replay.status_code, 200)
        self.assertEqual(replay.json()["status"], "replayed")
        self.assertEqual(ContactOutcome.objects.count(), 1)

    def test_replay_is_acknowledged_after_source_is_deactivated(self):
        first = self.post_outcome()
        self.assertEqual(first.status_code, 200)
        self.feed.is_active = False
        self.feed.save(update_fields=["is_active"])
        replay = self.post_outcome()
        self.assertEqual(replay.status_code, 200)
        self.assertEqual(replay.json()["status"], "replayed")
        self.assertEqual(ContactOutcome.objects.count(), 1)

    def test_wrong_number_blocks_worklist_after_successful_outcome(self):
        before = self.client.post(reverse("worklist"), {"care_manager": "Outcome Manager", "page": 1, "page_size": 50}, format="json")
        self.assertEqual(before.json()["count"], 1)
        response = self.post_outcome(outcome="wrong_number")
        self.assertEqual(response.status_code, 200)
        after = self.client.post(reverse("worklist"), {"care_manager": "Outcome Manager", "page": 1, "page_size": 50}, format="json")
        self.assertEqual(after.json()["count"], 0)

    def test_blocked_channel_and_assignment_are_denied(self):
        self.member.contact_prefs = {"do_not_contact": False, "phone": False, "sms": True}
        self.member.save()
        blocked = self.post_outcome(channel="phone")
        self.assertEqual(blocked.status_code, 400)
        self.assertEqual(blocked.json(), {"error": "channel_not_allowed"})
        self.member.contact_prefs = {"do_not_contact": False, "phone": True, "sms": False}
        self.member.care_manager = self.other_manager
        self.member.save()
        unauthorized = self.post_outcome(key="assignment-key")
        self.assertEqual(unauthorized.status_code, 404)
        self.assertEqual(unauthorized.json(), {"error": "member_not_found"})

    def test_cross_tenant_and_operator_attempts_are_denied(self):
        other = GoldenMember.objects.create(
            tenant=self.other_tenant, source_feed=self.other_feed, care_manager=self.other_tenant_manager, mbr_id="other-member",
            first_name="Invented", last_name="Other", birth_year=1980, sex="F", phone="5550004444",
            preferred_language="en", risk_tier=2, open_gaps=["EED"],
            contact_prefs={"do_not_contact": False, "phone": True, "sms": False}, enrollment_status="active",
        )
        cross_tenant = self.post_outcome(key="cross-tenant", mbr_id=other.mbr_id)
        self.assertEqual(cross_tenant.status_code, 404)
        operator = User.objects.create_user(username="outcome-operator", password="invented-password")
        TenantMembership.objects.create(user=operator, tenant=self.tenant, role=TenantMembership.Role.OPERATOR)
        operator_client = APIClient()
        operator_client.credentials(HTTP_AUTHORIZATION=f"Token {Token.objects.create(user=operator).key}")
        denied = self.post_outcome(key="operator-key", client=operator_client)
        self.assertEqual(denied.status_code, 403)

    def test_older_source_export_does_not_overwrite_newer_local_state(self):
        self.assertEqual(self.post_outcome(occurred_at="2026-01-05T12:00:00+00:00").status_code, 200)
        old_row = {
            "mbr_id": "outcome-member", "first_name": "Invented", "last_name": "Outcome", "birth_year": 1980,
            "sex": "F", "phone": "5550003333", "preferred_language": "en", "risk_tier": 3,
            "open_gaps": ["EED"], "care_manager": "Outcome Manager", "last_contact_at": "2026-01-04T12:00:00+00:00",
            "last_contact_outcome": "voicemail", "contact_prefs": {"do_not_contact": False, "phone": True, "sms": False},
            "enrollment_status": "active",
        }
        envelope = {"snapshot_date": "2026-01-04", "page": 1, "page_size": 1, "total_pages": 1, "next_page": None, "data": [old_row]}
        ingest_payload(tenant=self.tenant, source=self.feed, record_type=SourceRecord.RecordType.MEMBER, payload=envelope)
        member = GoldenMember.objects.get(pk=self.member.pk)
        self.assertEqual(member.last_contact_outcome, "reached")
        self.assertEqual(member.last_contact_at.isoformat(), "2026-01-05T12:00:00+00:00")

    def test_failure_during_audit_rolls_back_outcome_and_projection(self):
        from core.services.outcomes import persist_outcome

        membership = TenantMembership.objects.get(user=self.user, tenant=self.tenant)
        with patch("core.services.outcomes.MergeAudit.objects.create", side_effect=RuntimeError("audit failure")):
            with self.assertRaises(RuntimeError):
                persist_outcome(
                    membership=membership, actor=self.user, source=self.feed, mbr_id=self.member.mbr_id,
                    outcome="reached", occurred_at=datetime(2026, 1, 5, 12, tzinfo=timezone.utc),
                    channel="phone", idempotency_key="rollback-key",
                )
        self.assertEqual(ContactOutcome.objects.count(), 0)
        member = GoldenMember.objects.get(pk=self.member.pk)
        self.assertIsNone(member.last_contact_at)
        self.assertIsNone(member.last_contact_outcome)


class OutcomeConcurrencyTests(TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        self.tenant = Tenant.objects.create(slug="outcome-concurrency")
        self.feed = SourceFeed.objects.create(tenant=self.tenant, slug="northstar", display_name="Northstar")
        self.manager = CareManager.objects.create(tenant=self.tenant, name="Concurrency Manager")
        self.user = User.objects.create_user(username="concurrency-outcome", password="invented-password")
        self.membership = TenantMembership.objects.create(user=self.user, tenant=self.tenant, role=TenantMembership.Role.CARE_MANAGER, care_manager=self.manager)
        self.member = GoldenMember.objects.create(
            tenant=self.tenant, source_feed=self.feed, care_manager=self.manager, mbr_id="concurrent-outcome",
            first_name="Invented", last_name="Concurrent", birth_year=1980, sex="F", phone="5550005555",
            preferred_language="en", risk_tier=2, open_gaps=["EED"],
            contact_prefs={"do_not_contact": False, "phone": True, "sms": False}, enrollment_status="active",
        )

    def test_concurrent_same_key_creates_one_outcome(self):
        from core.services.outcomes import persist_outcome

        def write_once(_):
            try:
                membership = TenantMembership.objects.select_related("tenant", "care_manager").get(pk=self.membership.pk)
                actor = User.objects.get(pk=self.user.pk)
                return persist_outcome(
                    membership=membership, actor=actor, source=self.feed, mbr_id=self.member.mbr_id,
                    outcome="reached", occurred_at=datetime(2026, 1, 5, 12, tzinfo=timezone.utc), channel="phone",
                    idempotency_key="concurrent-key",
                )
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(write_once, range(2)))
        self.assertEqual(ContactOutcome.objects.filter(tenant=self.tenant).count(), 1)
        self.assertEqual(sorted(result.status for result in results), ["created", "replayed"])


class OutreachExportTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.tenant = Tenant.objects.create(slug="export-alpha")
        self.other_tenant = Tenant.objects.create(slug="export-beta")
        self.feed = SourceFeed.objects.create(tenant=self.tenant, slug="northstar", display_name="Northstar")
        self.manager = CareManager.objects.create(tenant=self.tenant, name="Export Manager")
        self.user = User.objects.create_user(username="flow-export", password="invented-password")
        TenantMembership.objects.create(user=self.user, tenant=self.tenant, role=TenantMembership.Role.FLOW_EXPORT)
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {Token.objects.create(user=self.user).key}")

    def make_member(self, mbr_id="export-member", **kwargs):
        values = {
            "tenant": self.tenant, "source_feed": self.feed, "care_manager": self.manager,
            "mbr_id": mbr_id, "first_name": "Invented", "last_name": "Export",
            "birth_year": 1980, "sex": "F", "phone": "5550007777", "preferred_language": "en",
            "risk_tier": 3, "open_gaps": ["EED"],
            "contact_prefs": {"do_not_contact": False, "phone": True, "sms": False},
            "enrollment_status": "active",
        }
        values.update(kwargs)
        return GoldenMember.objects.create(**values)

    @override_settings(OUTREACH_EXPORT_ENABLED=True)
    def test_export_has_exact_upsert_allowlist_and_no_store(self):
        member = self.make_member()
        bootstrap_export_events(self.tenant)
        response = self.client.get(reverse("outreach-export"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Cache-Control"], "no-store")
        self.assertEqual(set(response.json()["events"][0]), {
            "mbr_id", "first_name", "preferred_language", "care_manager", "open_gaps", "priority",
        })
        self.assertEqual(response.json()["events"][0]["mbr_id"], str(member.pk))

    @override_settings(OUTREACH_EXPORT_ENABLED=True)
    def test_ineligible_members_never_export_and_transitions_emit_tombstones(self):
        blocked = self.make_member(mbr_id="blocked", contact_prefs={"do_not_contact": True, "phone": True, "sms": False})
        self.assertEqual(bootstrap_export_events(self.tenant), 0)
        self.assertEqual(OutreachExportEvent.objects.count(), 0)
        eligible = self.make_member(mbr_id="transition")
        record_export_change(member=eligible, was_eligible=False, reason="bootstrap", event_key="bootstrap:transition")
        eligible.contact_prefs = {"do_not_contact": True, "phone": True, "sms": False}
        eligible.save(update_fields=["contact_prefs", "updated_at"])
        record_export_change(member=eligible, was_eligible=True, reason="consent_revoked", event_key="change:transition:blocked")
        response = self.client.get(reverse("outreach-export"))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(any(event.get("deleted") for event in response.json()["events"]))
        self.assertNotIn(str(blocked.pk), response.content.decode())

    @override_settings(OUTREACH_EXPORT_ENABLED=True)
    def test_current_ineligibility_rewrites_queued_upsert_to_tombstone(self):
        member = self.make_member()
        record_export_change(member=member, was_eligible=False, reason="bootstrap", event_key="bootstrap:queued")
        member.enrollment_status = GoldenMember.EnrollmentStatus.DECEASED
        member.save(update_fields=["enrollment_status", "updated_at"])
        response = self.client.get(reverse("outreach-export"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["events"][0], {"mbr_id": str(member.pk), "deleted": True, "reason": "currently_ineligible"})

    @override_settings(OUTREACH_EXPORT_ENABLED=True)
    def test_bootstrap_is_idempotent_and_cursor_is_signed_and_tenant_bound(self):
        self.make_member()
        self.assertEqual(bootstrap_export_events(self.tenant), 1)
        self.assertEqual(bootstrap_export_events(self.tenant), 0)
        first = self.client.get(reverse("outreach-export"), {"limit": 1})
        cursor = first.json()["next_cursor"]
        end = self.client.get(reverse("outreach-export"), {"cursor": cursor, "limit": 1})
        self.assertEqual(end.status_code, 200)
        self.assertIn("next_cursor", end.json())
        tampered = self.client.get(reverse("outreach-export"), {"cursor": cursor[:-1] + ("A" if cursor[-1] != "A" else "B")})
        self.assertEqual(tampered.status_code, 400)

    @override_settings(OUTREACH_EXPORT_ENABLED=True)
    def test_exhausted_cursor_polls_new_events_and_retirement_is_idempotent(self):
        member = self.make_member(mbr_id="merge-source")
        bootstrap_export_events(self.tenant)
        first = self.client.get(reverse("outreach-export"), {"limit": 1})
        cursor = first.json()["next_cursor"]
        exhausted = self.client.get(reverse("outreach-export"), {"cursor": cursor, "limit": 1})
        self.assertEqual(exhausted.json()["events"], [])

        second = self.make_member(mbr_id="new-after-checkpoint")
        record_export_change(member=second, was_eligible=False, reason="new_member", event_key="new:event")
        polled = self.client.get(reverse("outreach-export"), {"cursor": exhausted.json()["next_cursor"], "limit": 1})
        self.assertEqual([event["mbr_id"] for event in polled.json()["events"]], [str(second.pk)])

        retirement = retire_merged_member(tenant=self.tenant, member_id=member.pk)
        self.assertEqual(retirement.payload, {"mbr_id": str(member.pk), "deleted": True, "reason": "merged"})
        self.assertEqual(retire_merged_member(tenant=self.tenant, member_id=member.pk), retirement)
        self.assertEqual(OutreachExportEvent.objects.filter(event_key=f"retirement:merged:{member.pk}").count(), 1)

        self.assertFalse(GoldenMember.objects.get(pk=member.pk).retired_at is None)
        self.assertNotIn(member.pk, [m.pk for m in prioritized_members(GoldenMember.objects.filter(tenant=self.tenant))])

    @override_settings(OUTREACH_EXPORT_ENABLED=True)
    def test_consent_death_merge_restore_and_replay_are_independent_transitions(self):
        member = self.make_member(mbr_id="transition-member")
        self.assertIsNotNone(record_export_change(member=member, was_eligible=False, reason="bootstrap", event_key="transition:bootstrap"))

        member.contact_prefs = {"do_not_contact": True, "phone": True, "sms": False}
        member.save(update_fields=["contact_prefs", "updated_at"])
        consent_event = record_export_change(member=member, was_eligible=True, reason="consent_revoked", event_key="transition:consent-revoked")
        self.assertEqual(consent_event.payload["reason"], "consent_revoked")

        member.enrollment_status = GoldenMember.EnrollmentStatus.DECEASED
        member.save(update_fields=["enrollment_status", "updated_at"])
        death_event = record_export_change(member=member, was_eligible=False, reason="deceased", event_key="transition:deceased")
        self.assertEqual(death_event.payload["reason"], "deceased")

        member.enrollment_status = GoldenMember.EnrollmentStatus.ACTIVE
        member.contact_prefs = {"do_not_contact": False, "phone": True, "sms": False}
        member.save(update_fields=["enrollment_status", "contact_prefs", "updated_at"])
        restored = record_export_change(member=member, was_eligible=False, reason="consent_restored", event_key="transition:restored")
        self.assertEqual(restored.kind, OutreachExportEvent.Kind.UPSERT)
        self.assertEqual(record_export_change(member=member, was_eligible=False, reason="replay", event_key="transition:restored"), restored)

    def test_priority_matches_worklist_policy(self):
        first = self.make_member(mbr_id="priority-high", risk_tier=4, open_gaps=["EED", "BCS"])
        second = self.make_member(mbr_id="priority-low", risk_tier=2, open_gaps=["EED"])
        ordered = prioritized_members(GoldenMember.objects.filter(tenant=self.tenant))
        self.assertEqual([member.pk for member in ordered], [first.pk, second.pk])
        self.assertEqual(priority_for(first)["risk_tier"], 4)
        self.assertEqual(priority_for(first)["open_gap_count"], 2)
        self.assertTrue(priority_for(first)["never_contacted"])
        self.assertEqual(priority_for(first)["tie_breaker"], [first.mbr_id, self.feed.slug, str(first.pk)])

    @override_settings(OUTREACH_EXPORT_ENABLED=True)
    def test_retired_member_is_hidden_from_lookup_and_worklist(self):
        member = self.make_member(mbr_id="retired-hidden")
        retire_merged_member(tenant=self.tenant, member_id=member.pk)
        operator = User.objects.create_user(username="retirement-operator", password="invented-password")
        TenantMembership.objects.create(user=operator, tenant=self.tenant, role=TenantMembership.Role.OPERATOR)
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {Token.objects.create(user=operator).key}")
        lookup = self.client.post(reverse("member-lookup"), {"mbr_id": member.mbr_id, "source": self.feed.slug}, format="json")
        worklist = self.client.post(reverse("worklist"), {"page": 1, "page_size": 50}, format="json")
        self.assertEqual(lookup.status_code, 404)
        self.assertEqual(worklist.json()["count"], 0)

    @override_settings(OUTREACH_EXPORT_ENABLED=False)
    def test_feature_flag_and_dedicated_role_are_enforced(self):
        self.assertEqual(self.client.get(reverse("outreach-export")).status_code, 404)
        operator = User.objects.create_user(username="export-operator", password="invented-password")
        TenantMembership.objects.create(user=operator, tenant=self.tenant, role=TenantMembership.Role.OPERATOR)
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {Token.objects.create(user=operator).key}")
        with self.settings(OUTREACH_EXPORT_ENABLED=True):
            self.assertEqual(self.client.get(reverse("outreach-export")).status_code, 403)


class OutreachExportConcurrencyTests(TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        self.tenant = Tenant.objects.create(slug="export-concurrency")
        self.feed = SourceFeed.objects.create(tenant=self.tenant, slug="northstar", display_name="Northstar")
        self.manager = CareManager.objects.create(tenant=self.tenant, name="Concurrency Manager")
        self.members = []
        for index in range(2):
            self.members.append(GoldenMember.objects.create(
                tenant=self.tenant, source_feed=self.feed, care_manager=self.manager,
                mbr_id=f"concurrent-export-{index}", first_name="Invented", last_name="Concurrency",
                birth_year=1980, sex="F", phone="5550001111", preferred_language="en",
                risk_tier=3, open_gaps=["EED"],
                contact_prefs={"do_not_contact": False, "phone": True, "sms": False},
                enrollment_status=GoldenMember.EnrollmentStatus.ACTIVE,
            ))

    def test_concurrent_writers_produce_gapless_ordered_events(self):
        def write_event(member_id):
            try:
                member = GoldenMember.objects.get(pk=member_id)
                return record_export_change(
                    member=member, was_eligible=False, reason="concurrent", event_key=f"concurrent:{member_id}",
                )
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as executor:
            events = list(executor.map(write_event, [member.pk for member in self.members]))
        self.assertEqual(OutreachExportEvent.objects.filter(tenant=self.tenant).count(), 2)
        self.assertEqual(sorted(event.sequence for event in events), [1, 2])
