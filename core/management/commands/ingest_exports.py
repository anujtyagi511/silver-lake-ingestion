from django.core.management.base import BaseCommand, CommandError

from core.models import SourceFeed, SourceRecord, Tenant
from core.services.ingestion import ingest_file


class Command(BaseCommand):
    help = "Ingest private member or claim exports without emitting source rows."

    def add_arguments(self, parser):
        parser.add_argument("--tenant", required=True)
        parser.add_argument("--source", required=True)
        parser.add_argument("--member-file", action="append", default=[])
        parser.add_argument("--claims-file", action="append", default=[])

    def handle(self, *args, **options):
        if not options["member_file"] and not options["claims_file"]:
            raise CommandError("At least one export file is required")
        tenant, _ = Tenant.objects.get_or_create(slug=options["tenant"])
        source, _ = SourceFeed.objects.get_or_create(
            tenant=tenant, slug=options["source"], defaults={"display_name": options["source"]},
        )
        totals = {"received": 0, "applied": 0, "duplicate": 0, "stale": 0, "quarantined": 0, "failed": 0}
        for path in options["member_file"]:
            result = ingest_file(tenant=tenant, source=source, path=path, record_type=SourceRecord.RecordType.MEMBER)
            for key in totals:
                totals[key] += getattr(result, key)
        for path in options["claims_file"]:
            result = ingest_file(tenant=tenant, source=source, path=path, record_type=SourceRecord.RecordType.CLAIM)
            for key in totals:
                totals[key] += getattr(result, key)
        self.stdout.write(self.style.SUCCESS(
            "Ingestion complete: " + ", ".join(f"{key}={value}" for key, value in totals.items())
        ))
