import hashlib
import json
from dataclasses import dataclass
from datetime import timezone as dt_timezone

from django.db import IntegrityError, transaction
from django.utils import timezone

from core.models import ContactOutcome, GoldenMember, MergeAudit, SourceFeed, TenantMembership
from core.services.eligibility import contact_eligibility
from core.services.export import record_export_change


class OutcomeWriteError(Exception):
    def __init__(self, code, status=409):
        super().__init__(code)
        self.code = code
        self.status = status


@dataclass
class OutcomeWriteResult:
    outcome: ContactOutcome
    status: str


def canonical_payload(tenant, actor, source, member, outcome, occurred_at, channel):
    payload = {
        "tenant": str(tenant.pk),
        "actor": str(actor.pk),
        "operation": "contact_outcome",
        "source": source.slug,
        "mbr_id": member.mbr_id,
        "outcome": outcome,
        "occurred_at": occurred_at.astimezone(dt_timezone.utc).isoformat(),
        "channel": channel or "",
    }
    return payload


def payload_fingerprint(payload):
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _response_event(member, source, outcome, occurred_at, channel, status, outcome_id):
    return OutcomeWriteResult(
        outcome={
            "id": outcome_id,
            "mbr_id": member.mbr_id,
            "source": source.slug,
            "outcome": outcome,
            "occurred_at": occurred_at,
            "channel": channel or "",
            "status": status,
        },
        status=status,
    )


def _update_projection(member, event, event_fingerprint):
    current_time = member.last_contact_at
    current_provenance = member.field_provenance or {}
    current = current_provenance.get("last_contact_at") or {}
    current_tie = current.get("tie_key", "")
    incoming_tie = event_fingerprint
    wins = current_time is None or event.occurred_at > current_time or (event.occurred_at == current_time and incoming_tie > current_tie)
    changed_fields = {"event_key": event.event_key, "projection_updated": wins}
    if not wins:
        return changed_fields
    provenance = dict(current_provenance)
    provenance["last_contact_at"] = {
        "source": "local",
        "event_key": event.event_key,
        "fingerprint": event_fingerprint,
        "effective_at": event.occurred_at.isoformat(),
        "tie_key": incoming_tie,
    }
    provenance["last_contact_outcome"] = dict(provenance["last_contact_at"])
    member.last_contact_at = event.occurred_at
    member.last_contact_outcome = event.outcome
    member.field_provenance = provenance
    member.save(update_fields=["last_contact_at", "last_contact_outcome", "field_provenance", "updated_at"])
    return changed_fields


def persist_outcome(*, membership, actor, source, mbr_id, outcome, occurred_at, channel, idempotency_key):
    tenant = membership.tenant
    with transaction.atomic():
        existing = ContactOutcome.objects.select_for_update().filter(
            tenant=tenant, actor=actor, operation="contact_outcome", idempotency_key=idempotency_key,
        ).first()
        if existing:
            existing_member = existing.member
            existing_source = existing_member.source_feed
            same_identity = existing_member.mbr_id == mbr_id and existing_member.source_feed_id == source.pk
            incoming_fingerprint = None
            if same_identity:
                incoming_fingerprint = payload_fingerprint(
                    canonical_payload(tenant, actor, source, existing_member, outcome, occurred_at, channel)
                )
            if same_identity and existing.payload_fingerprint == incoming_fingerprint:
                return _response_event(existing_member, existing_source, existing.outcome, existing.occurred_at, existing.channel, "replayed", existing.pk)
            raise OutcomeWriteError("idempotency_key_conflict")

        if not source.is_active:
            raise OutcomeWriteError("source_not_found", status=404)

        member_qs = GoldenMember.objects.select_for_update().select_related("source_feed", "care_manager").filter(
            tenant=tenant, source_feed=source, mbr_id=mbr_id, care_manager_id=membership.care_manager_id,
        )
        members = list(member_qs)
        if not members:
            raise OutcomeWriteError("member_not_found", status=404)
        if len(members) > 1:
            raise OutcomeWriteError("ambiguous_member_identity")
        member = members[0]
        eligibility = contact_eligibility(member)
        if not eligibility["eligible_for_outreach"]:
            raise OutcomeWriteError("contact_not_eligible")
        if channel and channel not in eligibility["allowed_channels"]:
            raise OutcomeWriteError("channel_not_allowed", status=400)

        canonical = canonical_payload(tenant, actor, source, member, outcome, occurred_at, channel)
        event_fingerprint = payload_fingerprint(canonical)
        event_key = f"local:{actor.pk}:{idempotency_key}"
        try:
            with transaction.atomic():
                event = ContactOutcome.objects.create(
                    tenant=tenant, member=member, care_manager=membership.care_manager, occurred_at=occurred_at,
                    outcome=outcome, channel=channel or "", actor=actor, origin="local", operation="contact_outcome",
                    event_key=event_key, idempotency_key=idempotency_key, payload_fingerprint=event_fingerprint,
                )
        except IntegrityError:
            existing = ContactOutcome.objects.select_for_update().get(
                tenant=tenant, actor=actor, operation="contact_outcome", idempotency_key=idempotency_key,
            )
            if existing.payload_fingerprint == event_fingerprint:
                return _response_event(existing.member, existing.member.source_feed, existing.outcome, existing.occurred_at, existing.channel, "replayed", existing.pk)
            raise OutcomeWriteError("idempotency_key_conflict")

        was_exportable = contact_eligibility(member)["eligible_for_outreach"]
        changed = _update_projection(member, event, event_fingerprint)
        if changed["projection_updated"]:
            record_export_change(
                member=member,
                was_eligible=was_exportable,
                reason="contact_outcome",
                event_key=f"outcome-export:{event.pk}",
            )
        MergeAudit.objects.create(
            tenant=tenant, member=member, decision_key=f"outcome:{event.pk}",
            changed_fields=changed, reason="local contact outcome",
        )
        return _response_event(member, source, outcome, occurred_at, channel, "created", event.pk)
