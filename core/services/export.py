import base64
import hashlib
import hmac
import json
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from core.models import GoldenMember, OutreachExportEvent, Tenant
from core.services.eligibility import contact_eligibility


EXPORT_FIELDS = {"mbr_id", "first_name", "preferred_language", "care_manager", "open_gaps", "priority"}


def priority_for(member):
    """Stable, explainable priority components used by the existing worklist policy."""
    return {
        "risk_tier": member.risk_tier or 0,
        "open_gap_count": len(set(member.open_gaps or [])),
        "never_contacted": member.last_contact_at is None,
        "last_contact_at": member.last_contact_at.isoformat() if member.last_contact_at else None,
        "tie_breaker": [member.mbr_id, member.source_feed.slug, str(member.pk)],
    }


def upsert_payload(member):
    return {
        "mbr_id": str(member.pk),
        "first_name": member.first_name,
        "preferred_language": member.preferred_language,
        "care_manager": member.care_manager.name if member.care_manager else None,
        "open_gaps": list(member.open_gaps or []),
        "priority": priority_for(member),
    }


def tombstone_payload(member, reason):
    return {"mbr_id": str(member.pk), "deleted": True, "reason": reason}


def _has_exported_upsert(tenant, member):
    return OutreachExportEvent.objects.filter(
        tenant=tenant, golden_member_id=member.pk, kind=OutreachExportEvent.Kind.UPSERT,
    ).exists()


@transaction.atomic
def record_export_change(*, member, was_eligible=None, reason, event_key):
    """Append one event inside the caller's transaction; tenant row lock serializes sequences."""
    tenant = Tenant.objects.select_for_update().get(pk=member.tenant_id)
    existing = OutreachExportEvent.objects.filter(tenant=tenant, event_key=event_key).first()
    if existing:
        return existing
    eligible = contact_eligibility(member)["eligible_for_outreach"]
    was_eligible = bool(was_eligible) or _has_exported_upsert(tenant, member)
    if not eligible and not was_eligible:
        return None
    kind = OutreachExportEvent.Kind.UPSERT if eligible else OutreachExportEvent.Kind.TOMBSTONE
    payload = upsert_payload(member) if eligible else tombstone_payload(member, reason)
    next_sequence = (OutreachExportEvent.objects.filter(tenant=tenant).order_by("-sequence").values_list("sequence", flat=True).first() or 0) + 1
    return OutreachExportEvent.objects.create(
        tenant=tenant,
        sequence=next_sequence,
        event_key=event_key,
        kind=kind,
        golden_member_id=member.pk,
        mbr_id=str(member.pk),
        payload=payload,
    )


@transaction.atomic
def bootstrap_export_events(tenant):
    """Create missing initial upserts without reading or reprocessing source files."""
    created = 0
    members = GoldenMember.objects.filter(tenant=tenant).select_related("care_manager")
    for member in members:
        if not contact_eligibility(member)["eligible_for_outreach"]:
            continue
        event_key = f"bootstrap:{member.pk}"
        existed = OutreachExportEvent.objects.filter(tenant=tenant, event_key=event_key).exists()
        event = record_export_change(
            member=member, was_eligible=False, reason="bootstrap", event_key=event_key,
        )
        created += int(event is not None and not existed)
    return created


def _sign(value):
    return hmac.new(settings.SECRET_KEY.encode(), value.encode(), hashlib.sha256).digest()


def encode_cursor(tenant, position, watermark):
    raw = json.dumps({"tenant": str(tenant.pk), "position": position, "watermark": watermark}, separators=(",", ":"))
    body = base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")
    signature = base64.urlsafe_b64encode(_sign(body)).decode().rstrip("=")
    return f"{body}.{signature}"


def decode_cursor(tenant, cursor):
    try:
        body, signature = cursor.split(".", 1)
        expected = base64.urlsafe_b64encode(_sign(body)).decode().rstrip("=")
        if not hmac.compare_digest(signature, expected):
            raise ValueError
        raw = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))
        value = json.loads(raw)
        if value["tenant"] != str(tenant.pk):
            raise ValueError
        return int(value["position"]), int(value["watermark"])
    except (ValueError, KeyError, TypeError, json.JSONDecodeError):
        raise ValueError("invalid_cursor")


def export_page(*, tenant, cursor=None, limit=100):
    # Serialize the snapshot boundary with event writers. A writer that commits
    # after this lock is released will be visible when the exhausted cursor is
    # polled again, because its watermark is refreshed below.
    with transaction.atomic():
        tenant = Tenant.objects.select_for_update().get(pk=tenant.pk)
        cutoff = timezone.now() - timedelta(days=settings.OUTREACH_EXPORT_RETENTION_DAYS)
        retained = OutreachExportEvent.objects.filter(tenant=tenant, created_at__gte=cutoff)
        current_watermark = retained.order_by("-sequence").values_list("sequence", flat=True).first() or 0
        if cursor:
            position, watermark = decode_cursor(tenant, cursor)
            oldest = retained.order_by("sequence").values_list("sequence", flat=True).first()
            if oldest is not None and position < oldest - 1:
                raise ValueError("cursor_expired")
            if position >= watermark:
                watermark = current_watermark
        else:
            position = 0
            watermark = current_watermark

        events = list(retained.filter(
            sequence__gt=position, sequence__lte=watermark,
        ).order_by("sequence")[:limit])
        results = []
        for event in events:
            if event.kind == OutreachExportEvent.Kind.UPSERT:
                member = GoldenMember.objects.filter(pk=event.golden_member_id, tenant=tenant).select_related("care_manager").first()
                if not member or not contact_eligibility(member)["eligible_for_outreach"]:
                    results.append(tombstone_payload(member, "currently_ineligible") if member else {"mbr_id": event.mbr_id, "deleted": True, "reason": "member_unavailable"})
                else:
                    results.append(upsert_payload(member))
            else:
                results.append(event.payload)
        next_position = events[-1].sequence if events else position
        return results, encode_cursor(tenant, next_position, watermark)
