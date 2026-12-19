import os

from django.contrib.auth.models import User
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from rest_framework.authtoken.models import Token

from core.models import CareManager, SourceFeed, Tenant, TenantMembership


class Command(BaseCommand):
    help = "Provision private, idempotent reviewer access from environment configuration."

    def handle(self, *args, **options):
        call_command("migrate", interactive=False, verbosity=0)
        required = (
            "BOOTSTRAP_TENANT_SLUG", "BOOTSTRAP_SOURCE_SLUG", "BOOTSTRAP_OPERATOR_USERNAME",
            "BOOTSTRAP_OPERATOR_PASSWORD", "BOOTSTRAP_OPERATOR_TOKEN", "BOOTSTRAP_CARE_USERNAME",
            "BOOTSTRAP_CARE_PASSWORD", "BOOTSTRAP_CARE_TOKEN",
        )
        missing = [name for name in required if not os.environ.get(name)]
        if missing:
            raise CommandError("bootstrap configuration incomplete")

        tenant, _ = Tenant.objects.get_or_create(slug=os.environ["BOOTSTRAP_TENANT_SLUG"])
        SourceFeed.objects.get_or_create(
            tenant=tenant,
            slug=os.environ["BOOTSTRAP_SOURCE_SLUG"],
            defaults={"display_name": os.environ["BOOTSTRAP_SOURCE_SLUG"]},
        )
        operator = self._user(
            os.environ["BOOTSTRAP_OPERATOR_USERNAME"], os.environ["BOOTSTRAP_OPERATOR_PASSWORD"],
        )
        TenantMembership.objects.get_or_create(user=operator, tenant=tenant, defaults={"role": TenantMembership.Role.OPERATOR})
        self._token(operator, os.environ["BOOTSTRAP_OPERATOR_TOKEN"])

        care_user = self._user(os.environ["BOOTSTRAP_CARE_USERNAME"], os.environ["BOOTSTRAP_CARE_PASSWORD"])
        manager_name = os.environ.get("BOOTSTRAP_CARE_MANAGER_NAME")
        if manager_name:
            manager = CareManager.objects.filter(tenant=tenant, name=manager_name).first()
            if manager:
                TenantMembership.objects.get_or_create(
                    user=care_user,
                    tenant=tenant,
                    defaults={"role": TenantMembership.Role.CARE_MANAGER, "care_manager": manager},
                )
        self._token(care_user, os.environ["BOOTSTRAP_CARE_TOKEN"])
        self.stdout.write(self.style.SUCCESS("access bootstrap complete"))

    @staticmethod
    def _user(username, password):
        user, _ = User.objects.get_or_create(username=username)
        user.set_password(password)
        user.is_active = True
        user.save(update_fields=["password", "is_active"])
        return user

    @staticmethod
    def _token(user, key):
        if not Token.objects.filter(user=user, key=key).exists():
            Token.objects.filter(user=user).delete()
            Token.objects.filter(key=key).delete()
            Token.objects.create(user=user, key=key)
