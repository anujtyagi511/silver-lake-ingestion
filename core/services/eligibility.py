from core.models import GoldenMember


def contact_eligibility(member):
    """Return contact safety only; open-care-gap prioritization is intentionally excluded."""
    reasons = []
    preferences = member.contact_prefs or {}
    provenance = member.field_provenance or {}

    if member.retired_at is not None:
        reasons.append("retired")
    if member.enrollment_status == GoldenMember.EnrollmentStatus.DECEASED:
        reasons.append("deceased")
    elif member.enrollment_status == GoldenMember.EnrollmentStatus.PENDING:
        reasons.append("pending_enrollment")
    elif member.enrollment_status != GoldenMember.EnrollmentStatus.ACTIVE:
        reasons.append("unknown_enrollment_status")

    if preferences.get("do_not_contact") is True:
        reasons.append("do_not_contact")
    elif preferences.get("do_not_contact") is not False:
        reasons.append("consent_unknown")
    if (provenance.get("contact_prefs") or {}).get("resolution") == "pending":
        reasons.append("consent_conflict_pending")

    allowed_channels = [channel for channel in ("phone", "sms") if preferences.get(channel) is True]
    if not allowed_channels:
        reasons.append("no_allowed_channel")
    if allowed_channels and not (member.phone or "").strip():
        reasons.append("missing_phone")
    if member.last_contact_outcome == GoldenMember.ContactOutcome.WRONG_NUMBER:
        reasons.append("wrong_number_unverified")

    reasons = list(dict.fromkeys(reasons))
    return {
        "eligible_for_outreach": not reasons,
        "blocking_reasons": reasons,
        "allowed_channels": allowed_channels if "missing_phone" not in reasons else [],
    }
