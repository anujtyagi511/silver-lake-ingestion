import hashlib
import json
from dataclasses import dataclass
from datetime import date, datetime, time, timezone
from pathlib import Path

from django.db import IntegrityError, transaction
from django.utils import timezone as django_timezone

from core.models import (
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
)
from core.services.eligibility import contact_eligibility
from core.services.export import record_export_change


MEMBER_REQUIRED = {
    "mbr_id", "first_name", "last_name", "birth_year", "sex", "phone",
    "preferred_language", "risk_tier", "open_gaps", "care_manager",
    "last_contact_at", "last_contact_outcome", "contact_prefs", "enrollment_status",
}
MEMBER_ENVELOPE_REQUIRED = {"snapshot_date", "page", "page_size", "total_pages", "next_page", "data"}
CLAIM_REQUIRED = {"mbr_id", "code", "note", "received_date", "service_date"}
OUTCOMES = {choice.value for choice in GoldenMember.ContactOutcome}
ENROLLMENTS = {choice.value for choice in GoldenMember.EnrollmentStatus}
SEXES = {choice.value for choice in GoldenMember.Sex}


class IngestionValidationError(ValueError):
    def __init__(self, reason_code):
        super().__init__(reason_code)
        self.reason_code = reason_code


@dataclass(frozen=True)
class NormalizedMember:
    raw: dict
    normalized: dict
    snapshot_date: date
    fingerprint: str


@dataclass(frozen=True)
class NormalizedClaim:
    raw: dict
    normalized: dict
    fingerprint: str


@dataclass
class IngestionResult:
    run_id: str
    received: int = 0
    applied: int = 0
    duplicate: int = 0
    stale: int = 0
    quarantined: int = 0
    failed: int = 0

    def as_dict(self):
        return {
            "run_id": str(self.run_id),
            "received": self.received,
            "applied": self.applied,
            "duplicate": self.duplicate,
            "stale": self.stale,
            "quarantined": self.quarantined,
            "failed": self.failed,
        }


def canonical_json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def fingerprint(value):
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def parse_date(value):
    if not isinstance(value, str):
        raise IngestionValidationError("invalid_date")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise IngestionValidationError("invalid_date") from exc


def parse_timestamp(value):
    if not isinstance(value, str):
        raise IngestionValidationError("invalid_contact_timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise IngestionValidationError("invalid_contact_timestamp") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def normalize_member(row, snapshot_date_value, tenant, source):
    if not isinstance(row, dict) or not MEMBER_REQUIRED.issubset(row):
        raise IngestionValidationError("missing_member_fields")
    if not isinstance(row["mbr_id"], str) or not row["mbr_id"].strip():
        raise IngestionValidationError("invalid_member_identity")
    if not isinstance(row["birth_year"], int) or not 1900 <= row["birth_year"] <= datetime.now(timezone.utc).year:
        raise IngestionValidationError("invalid_birth_year")
    if row["sex"] not in SEXES or row["enrollment_status"] not in ENROLLMENTS:
        raise IngestionValidationError("invalid_member_enum")
    if not isinstance(row["risk_tier"], int) or not 1 <= row["risk_tier"] <= 4:
        raise IngestionValidationError("invalid_risk_tier")
    if not isinstance(row["open_gaps"], list) or not all(isinstance(item, str) and item for item in row["open_gaps"]):
        raise IngestionValidationError("invalid_open_gaps")
    if not isinstance(row["contact_prefs"], dict) or not all(isinstance(value, bool) for value in row["contact_prefs"].values()):
        raise IngestionValidationError("invalid_contact_preferences")
    if not isinstance(row["phone"], str) or not isinstance(row["care_manager"], str) or not row["care_manager"].strip():
        raise IngestionValidationError("invalid_member_text")

    contact_at = row["last_contact_at"]
    contact_outcome = row["last_contact_outcome"]
    if (contact_at is None) != (contact_outcome is None):
        raise IngestionValidationError("incomplete_contact_observation")
    normalized_at = parse_timestamp(contact_at) if contact_at is not None else None
    if contact_outcome is not None and contact_outcome not in OUTCOMES:
        raise IngestionValidationError("invalid_contact_outcome")
    snapshot_date = parse_date(snapshot_date_value)
    normalized = {
        "mbr_id": row["mbr_id"].strip(),
        "first_name": row["first_name"],
        "last_name": row["last_name"],
        "birth_year": row["birth_year"],
        "sex": row["sex"],
        "phone": row["phone"],
        "preferred_language": row["preferred_language"],
        "risk_tier": row["risk_tier"],
        "open_gaps": sorted(set(row["open_gaps"])),
        "care_manager": row["care_manager"].strip(),
        "last_contact_at": normalized_at,
        "last_contact_outcome": contact_outcome,
        "contact_prefs": dict(row["contact_prefs"]),
        "enrollment_status": row["enrollment_status"],
    }
    canonical = {**normalized, "last_contact_at": normalized_at.isoformat() if normalized_at else None}
    return NormalizedMember(row, normalized, snapshot_date, fingerprint({"tenant": str(tenant.pk), "source": str(source.pk), "snapshot_date": snapshot_date.isoformat(), "record": canonical}))


def normalize_claim(row, tenant, source):
    if not isinstance(row, dict) or not CLAIM_REQUIRED.issubset(row):
        raise IngestionValidationError("missing_claim_fields")
    if not isinstance(row["mbr_id"], str) or not row["mbr_id"].strip() or not isinstance(row["code"], str) or not row["code"].strip():
        raise IngestionValidationError("invalid_claim_identity")
    if not isinstance(row["note"], str):
        raise IngestionValidationError("invalid_claim_note")
    received_date = parse_date(row["received_date"])
    service_date = parse_date(row["service_date"])
    normalized = {
        "mbr_id": row["mbr_id"].strip(),
        "code": row["code"].strip(),
        "note": row["note"],
        "received_date": received_date,
        "service_date": service_date,
    }
    canonical = {**normalized, "received_date": received_date.isoformat(), "service_date": service_date.isoformat()}
    return NormalizedClaim(row, normalized, fingerprint({"tenant": str(tenant.pk), "source": str(source.pk), "record": canonical}))


def validate_envelope(payload, record_type):
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        raise IngestionValidationError("malformed_envelope")
    if record_type == SourceRecord.RecordType.MEMBER:
        if not MEMBER_ENVELOPE_REQUIRED.issubset(payload):
            raise IngestionValidationError("malformed_member_envelope")
        if not all(isinstance(payload.get(key), int) and payload[key] >= 1 for key in ("page", "page_size", "total_pages")):
            raise IngestionValidationError("invalid_page_metadata")
        return payload
    return payload


def _event_time(normalized):
    return normalized["last_contact_at"] or datetime.combine(normalized["_snapshot_date"], time.min, tzinfo=timezone.utc)


def _provenance_time(provenance):
    value = provenance.get("effective_at")
    return datetime.fromisoformat(value) if value else None


def _apply_member(tenant, source, record, normalized):
    try:
        manager, _ = CareManager.objects.get_or_create(tenant=tenant, name=normalized["care_manager"])
    except IntegrityError:
        manager = CareManager.objects.get(tenant=tenant, name=normalized["care_manager"])
    identity = {"tenant": tenant, "source_feed": source, "mbr_id": normalized["mbr_id"]}
    try:
        member = GoldenMember.objects.select_for_update().get(**identity)
        created = False
        was_exportable = contact_eligibility(member)["eligible_for_outreach"]
    except GoldenMember.DoesNotExist:
        was_exportable = False
        try:
            with transaction.atomic():
                member = GoldenMember.objects.create(
                    **identity,
                    first_name=normalized["first_name"], last_name=normalized["last_name"], birth_year=normalized["birth_year"],
                    sex=normalized["sex"], phone=normalized["phone"], preferred_language=normalized["preferred_language"],
                    risk_tier=normalized["risk_tier"], open_gaps=normalized["open_gaps"], care_manager=manager,
                    last_contact_at=normalized["last_contact_at"], last_contact_outcome=normalized["last_contact_outcome"],
                    contact_prefs=normalized["contact_prefs"], enrollment_status=normalized["enrollment_status"],
                    field_provenance={},
                )
            created = True
        except IntegrityError:
            member = GoldenMember.objects.select_for_update().get(**identity)
            created = False
    if created:
        changed = {field: normalized[field] for field in ("first_name", "last_name", "birth_year", "sex", "phone", "preferred_language", "risk_tier", "open_gaps", "care_manager", "last_contact_at", "last_contact_outcome", "contact_prefs", "enrollment_status")}
        member.field_provenance = {field: {"source": source.slug, "fingerprint": record.fingerprint, "effective_at": _event_time({**normalized, "_snapshot_date": record.snapshot_date}).isoformat(), "tie_key": fingerprint({"record": record.fingerprint, "field": field})} for field in changed}
        member.save(update_fields=["field_provenance", "updated_at"])
        record_export_change(member=member, was_eligible=False, reason="new_member", event_key=f"source:{record.fingerprint}")
        return member, True, False, changed

    normalized["_snapshot_date"] = record.snapshot_date
    incoming_time = _event_time(normalized)
    provenance = member.field_provenance or {}
    changed = {}
    conflicts = {}
    current_prefs = dict(member.contact_prefs or {})
    incoming_prefs = dict(normalized.get("contact_prefs") or {})
    preference_conflict = (
        isinstance(current_prefs.get("do_not_contact"), bool)
        and isinstance(incoming_prefs.get("do_not_contact"), bool)
        and current_prefs["do_not_contact"] != incoming_prefs["do_not_contact"]
    )
    if preference_conflict:
        conflicts["contact_prefs.do_not_contact"] = {
            "existing": current_prefs["do_not_contact"],
            "incoming": incoming_prefs["do_not_contact"],
            "resolution": "pending",
        }
    fields = ("first_name", "last_name", "birth_year", "sex", "phone", "preferred_language", "risk_tier", "open_gaps", "care_manager", "last_contact_at", "last_contact_outcome", "contact_prefs", "enrollment_status")
    for field in fields:
        value = normalized[field]
        if field == "care_manager":
            value = manager
        if value is None:
            continue
        old_provenance = provenance.get(field, {})
        old_time = _provenance_time(old_provenance)
        allow = old_time is None or incoming_time > old_time
        if old_time == incoming_time and getattr(member, field if field != "care_manager" else "care_manager_id") != (value if field != "care_manager" else manager.pk):
            allow = fingerprint({"incoming": record.fingerprint, "existing": old_provenance.get("fingerprint", "")}) > old_provenance.get("tie_key", "")
            conflicts[field] = {"incoming": record.fingerprint, "existing": old_provenance.get("fingerprint")}
        if field == "contact_prefs":
            current = dict(member.contact_prefs or {})
            incoming = dict(value)
            if preference_conflict:
                incoming["do_not_contact"] = True
                allow = True
            elif current.get("do_not_contact") is True:
                incoming["do_not_contact"] = True
            value = {**current, **incoming}
        if field == "enrollment_status" and member.enrollment_status == GoldenMember.EnrollmentStatus.DECEASED:
            value = GoldenMember.EnrollmentStatus.DECEASED
            allow = False
        if allow and getattr(member, field if field != "care_manager" else "care_manager_id") != (value if field != "care_manager" else manager.pk):
            setattr(member, field, value)
            changed[field] = value
            provenance[field] = {"source": source.slug, "fingerprint": record.fingerprint, "effective_at": incoming_time.isoformat(), "tie_key": fingerprint({"record": record.fingerprint, "field": field})}
    if preference_conflict:
        changed["contact_prefs"] = dict(member.contact_prefs or {})
        provenance["contact_prefs"] = {
            **provenance.get("contact_prefs", {}),
            "conflict": "do_not_contact",
            "resolution": "pending",
        }
    if conflicts:
        changed["__conflicts__"] = conflicts
    if changed:
        member.field_provenance = provenance
        member.save()
        record_export_change(
            member=member,
            was_eligible=was_exportable,
            reason="eligibility_changed" if was_exportable and not contact_eligibility(member)["eligible_for_outreach"] else "source_merge",
            event_key=f"source:{record.fingerprint}",
        )
    return member, bool(changed), not bool(changed), changed


def _persist_outcome(tenant, source, member, normalized, record_fingerprint):
    if normalized["last_contact_at"] is None:
        return False
    event_key = fingerprint({"tenant": str(tenant.pk), "source": source.slug, "mbr_id": member.mbr_id, "occurred_at": normalized["last_contact_at"].isoformat(), "outcome": normalized["last_contact_outcome"]})
    _, created = ContactOutcome.objects.get_or_create(
        tenant=tenant, event_key=event_key,
        defaults={
            "member": member, "occurred_at": normalized["last_contact_at"], "outcome": normalized["last_contact_outcome"],
            "origin": "source", "payload_fingerprint": record_fingerprint,
        },
    )
    return created


def _quarantine(tenant, run, source, record_type, reason_code, safe_reference, payload=None):
    QuarantineRecord.objects.create(
        tenant=tenant, ingestion_run=run, source_feed=source, record_type=record_type,
        reason_code=reason_code, safe_reference=safe_reference, payload=payload,
    )


def ingest_payload(*, tenant, source, record_type, payload):
    run = IngestionRun.objects.create(tenant=tenant, source_feed=source)
    result = IngestionResult(str(run.pk))
    try:
        envelope = validate_envelope(payload, record_type)
    except IngestionValidationError as exc:
        run.status = IngestionRun.Status.FAILED
        run.finished_at = django_timezone.now()
        run.save(update_fields=["status", "finished_at"])
        result.failed = 1
        return result

    snapshot_date = envelope.get("snapshot_date")
    for index, raw_row in enumerate(envelope["data"]):
        result.received += 1
        safe_reference = f"run-{run.pk}-row-{index}"
        try:
            normalized = normalize_member(raw_row, snapshot_date, tenant, source) if record_type == SourceRecord.RecordType.MEMBER else normalize_claim(raw_row, tenant, source)
            with transaction.atomic():
                existing = SourceRecord.objects.select_for_update().filter(tenant=tenant, source_feed=source, record_type=record_type, fingerprint=normalized.fingerprint).first()
                if existing:
                    if existing.status == "accepted":
                        result.duplicate += 1
                    else:
                        result.quarantined += 1
                    continue
                try:
                    source_record = SourceRecord.objects.create(
                        tenant=tenant, source_feed=source, ingestion_run=run, record_type=record_type,
                        fingerprint=normalized.fingerprint, payload=normalized.raw,
                        snapshot_date=normalized.snapshot_date if record_type == SourceRecord.RecordType.MEMBER else None,
                    )
                except IntegrityError:
                    result.duplicate += 1
                    continue
                if record_type == SourceRecord.RecordType.MEMBER:
                    normalized.normalized["_snapshot_date"] = normalized.snapshot_date
                    member, applied, stale, changed = _apply_member(tenant, source, source_record, normalized.normalized)
                    if applied:
                        result.applied += 1
                    if stale:
                        result.stale += 1
                    _persist_outcome(tenant, source, member, normalized.normalized, normalized.fingerprint)
                    if changed:
                        MergeAudit.objects.create(tenant=tenant, member=member, source_record=source_record, decision_key=normalized.fingerprint, changed_fields={key: str(value) for key, value in changed.items()}, reason="source merge")
                else:
                    member = GoldenMember.objects.filter(tenant=tenant, source_feed=source, mbr_id=normalized.normalized["mbr_id"]).first()
                    Claim.objects.create(tenant=tenant, source_feed=source, member=member, source_mbr_id=normalized.normalized["mbr_id"], code=normalized.normalized["code"], note=normalized.normalized["note"], received_date=normalized.normalized["received_date"], service_date=normalized.normalized["service_date"], fingerprint=normalized.fingerprint)
                    result.applied += 1
                    if member is None:
                        _quarantine(tenant, run, source, record_type, "unmatched_member", safe_reference)
                        result.quarantined += 1
        except IngestionValidationError as exc:
            _quarantine(tenant, run, source, record_type, exc.reason_code, safe_reference)
            result.quarantined += 1
        except Exception:
            _quarantine(tenant, run, source, record_type, "transaction_failed", safe_reference)
            result.quarantined += 1

    run.status = IngestionRun.Status.COMPLETED
    run.finished_at = django_timezone.now()
    run.received_count = result.received
    run.applied_count = result.applied
    run.duplicate_count = result.duplicate
    run.stale_count = result.stale
    run.quarantined_count = result.quarantined
    run.save(update_fields=["status", "finished_at", "received_count", "applied_count", "duplicate_count", "stale_count", "quarantined_count"])
    return result


def load_json_file(path):
    try:
        with Path(path).open("r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, json.JSONDecodeError) as exc:
        raise IngestionValidationError("malformed_json") from exc


def ingest_file(*, tenant, source, path, record_type):
    try:
        payload = load_json_file(path)
    except IngestionValidationError:
        run = IngestionRun.objects.create(tenant=tenant, source_feed=source, status=IngestionRun.Status.FAILED, finished_at=django_timezone.now())
        return IngestionResult(str(run.pk), failed=1)
    return ingest_payload(tenant=tenant, source=source, record_type=record_type, payload=payload)
