from django.db import transaction
from django.utils import timezone

from core.models import GoldenMember
from core.services.export import record_export_change


@transaction.atomic
def retire_merged_member(*, tenant, member_id):
    """Retire one explicitly selected member and publish its merge tombstone.

    Identity matching and merge selection remain outside this service. The
    caller must provide the already-resolved golden-member UUID.
    """
    member = GoldenMember.objects.select_for_update().get(
        tenant=tenant, pk=member_id,
    )
    if member.retired_at is None:
        member.retired_at = timezone.now()
        member.retirement_reason = "merged"
        member.save(update_fields=["retired_at", "retirement_reason", "updated_at"])
    return record_export_change(
        member=member,
        reason="merged",
        event_key=f"retirement:merged:{member.pk}",
    )
