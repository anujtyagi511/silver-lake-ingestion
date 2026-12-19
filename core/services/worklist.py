from datetime import datetime, timezone

from django.db import connection
from django.db.models import F, Func, IntegerField, Q

from core.models import GoldenMember, TenantMembership
from core.services.eligibility import contact_eligibility


def database_worklist_candidates(queryset):
    """Apply conservative, indexed/JSON-backed prefilters before Python safety verification."""
    queryset = queryset.filter(
        retired_at__isnull=True,
        enrollment_status=GoldenMember.EnrollmentStatus.ACTIVE,
        phone__gt="",
    ).filter(
        Q(contact_prefs__do_not_contact=False)
        & (Q(contact_prefs__phone=True) | Q(contact_prefs__sms=True))
    ).exclude(
        last_contact_outcome=GoldenMember.ContactOutcome.WRONG_NUMBER,
    ).exclude(
        open_gaps=[],
    )
    if connection.vendor == "postgresql":
        queryset = queryset.annotate(open_gap_count=Func(F("open_gaps"), function="jsonb_array_length", output_field=IntegerField()))
    return queryset.select_related("source_feed", "care_manager")


def prioritized_members(queryset):
    """Return fully eligible members in deterministic priority order."""
    candidates = list(database_worklist_candidates(queryset))
    eligible = [
        member for member in candidates
        if contact_eligibility(member)["eligible_for_outreach"]
        and isinstance(member.open_gaps, list)
        and len(set(member.open_gaps)) > 0
    ]
    max_time = datetime.max.replace(tzinfo=timezone.utc)
    eligible.sort(key=lambda member: (
        -(member.risk_tier or 0),
        -len(set(member.open_gaps)),
        0 if member.last_contact_at is None else 1,
        member.last_contact_at or max_time,
        member.mbr_id,
        member.source_feed.slug,
        str(member.id),
    ))
    return eligible


def scoped_worklist_queryset(membership, care_manager_name=None):
    queryset = GoldenMember.objects.filter(tenant=membership.tenant)
    if membership.role != TenantMembership.Role.OPERATOR:
        if membership.care_manager_id is None:
            return None, "care_manager_scope_required"
        if care_manager_name and care_manager_name != membership.care_manager.name:
            return None, "care_manager_scope_forbidden"
        care_manager_name = membership.care_manager.name
    if care_manager_name:
        queryset = queryset.filter(care_manager__name=care_manager_name)
    return queryset, None
