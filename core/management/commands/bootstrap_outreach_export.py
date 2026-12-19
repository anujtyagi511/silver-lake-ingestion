import os

from django.core.management.base import BaseCommand, CommandError

from core.models import Tenant
from core.services.export import bootstrap_export_events


class Command(BaseCommand):
    help = "Bootstrap the outreach export ledger from existing golden members."

    def handle(self, *args, **options):
        slug = os.environ.get("BOOTSTRAP_TENANT_SLUG")
        if not slug:
            raise CommandError("BOOTSTRAP_TENANT_SLUG is required")
        tenant = Tenant.objects.get(slug=slug)
        created = bootstrap_export_events(tenant)
        self.stdout.write(self.style.SUCCESS(f"outreach export bootstrap complete: {created} new events"))
