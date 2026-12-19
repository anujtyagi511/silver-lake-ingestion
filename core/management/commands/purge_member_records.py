from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from core.models import Claim, ContactOutcome, GoldenMember, MergeAudit, SourceFeed, SourceRecord, Tenant


class Command(BaseCommand):
    help = "Remove one explicitly confirmed member and directly related test records."

    def add_arguments(self, parser):
        parser.add_argument("--tenant-slug", required=True)
        parser.add_argument("--source-slug", required=True)
        parser.add_argument("--mbr-id", required=True)
        parser.add_argument("--confirm", action="store_true")

    def handle(self, *args, **options):
        if not options["confirm"]:
            raise CommandError("explicit --confirm is required")

        with transaction.atomic():
            tenant = Tenant.objects.get(slug=options["tenant_slug"])
            source = SourceFeed.objects.get(tenant=tenant, slug=options["source_slug"])
            member = GoldenMember.objects.select_for_update().filter(
                tenant=tenant, source_feed=source, mbr_id=options["mbr_id"],
            ).first()
            if member is None:
                self.stdout.write(self.style.SUCCESS("targeted member cleanup already complete"))
                return
            MergeAudit.objects.filter(tenant=tenant, member=member).delete()
            ContactOutcome.objects.filter(tenant=tenant, member=member).delete()
            Claim.objects.filter(tenant=tenant, member=member).delete()
            SourceRecord.objects.filter(
                tenant=tenant, source_feed=source, payload__mbr_id=options["mbr_id"],
            ).delete()
            member.delete()

        self.stdout.write(self.style.SUCCESS("targeted member cleanup complete"))
