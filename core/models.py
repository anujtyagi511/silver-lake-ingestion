import uuid

from django.contrib.auth.models import User
from django.db import models


class Tenant(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    slug = models.SlugField(max_length=80, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.slug


class TenantMembership(models.Model):
    class Role(models.TextChoices):
        OPERATOR = "operator", "Operator"
        CARE_MANAGER = "care_manager", "Care manager"
        AGENT = "agent", "Agent"

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="tenant_memberships")
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="memberships")
    role = models.CharField(max_length=20, choices=Role.choices)
    care_manager = models.CharField(max_length=160, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "tenant"], name="unique_user_tenant_membership")]
        indexes = [models.Index(fields=["tenant", "role"])]


class IngestionRun(models.Model):
    class Status(models.TextChoices):
        RUNNING = "running", "Running"
        COMPLETED = "completed", "Completed"
        FAILED = "failed", "Failed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(Tenant, on_delete=models.PROTECT, related_name="ingestion_runs")
    source = models.CharField(max_length=80)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.RUNNING)
    started_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    received_count = models.PositiveIntegerField(default=0)
    applied_count = models.PositiveIntegerField(default=0)
    duplicate_count = models.PositiveIntegerField(default=0)
    stale_count = models.PositiveIntegerField(default=0)
    quarantined_count = models.PositiveIntegerField(default=0)

    class Meta:
        indexes = [models.Index(fields=["tenant", "-started_at"])]


class SourceRecord(models.Model):
    class RecordType(models.TextChoices):
        MEMBER = "member", "Member"
        CLAIM = "claim", "Claim"

    tenant = models.ForeignKey(Tenant, on_delete=models.PROTECT, related_name="source_records")
    source = models.CharField(max_length=80)
    record_type = models.CharField(max_length=20, choices=RecordType.choices)
    fingerprint = models.CharField(max_length=64)
    payload = models.JSONField()
    snapshot_date = models.DateField(null=True, blank=True)
    received_at = models.DateTimeField(auto_now_add=True)
    status = models.CharField(max_length=20, default="accepted")

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=["tenant", "source", "record_type", "fingerprint"],
            name="unique_source_record_fingerprint",
        )]
        indexes = [models.Index(fields=["tenant", "source", "record_type"])]


class GoldenMember(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(Tenant, on_delete=models.PROTECT, related_name="members")
    source = models.CharField(max_length=80)
    mbr_id = models.CharField(max_length=160)
    first_name = models.CharField(max_length=160)
    last_name = models.CharField(max_length=160)
    birth_year = models.PositiveSmallIntegerField(null=True, blank=True)
    sex = models.CharField(max_length=32, blank=True)
    phone = models.CharField(max_length=64, blank=True)
    preferred_language = models.CharField(max_length=32, blank=True)
    risk_tier = models.PositiveSmallIntegerField(null=True, blank=True)
    open_gaps = models.JSONField(default=list)
    care_manager = models.CharField(max_length=160, blank=True)
    last_contact_at = models.DateTimeField(null=True, blank=True)
    last_contact_outcome = models.CharField(max_length=32, blank=True)
    contact_prefs = models.JSONField(default=dict)
    enrollment_status = models.CharField(max_length=32)
    field_provenance = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["tenant", "source", "mbr_id"], name="unique_tenant_source_member")]
        indexes = [
            models.Index(fields=["tenant", "source", "mbr_id"]),
            models.Index(fields=["tenant", "care_manager", "enrollment_status"]),
        ]


class ContactOutcome(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(Tenant, on_delete=models.PROTECT, related_name="contact_outcomes")
    member = models.ForeignKey(GoldenMember, on_delete=models.PROTECT, related_name="contact_outcomes")
    occurred_at = models.DateTimeField()
    outcome = models.CharField(max_length=32)
    channel = models.CharField(max_length=32, blank=True)
    actor = models.ForeignKey(User, on_delete=models.PROTECT, null=True, blank=True, related_name="contact_outcomes")
    origin = models.CharField(max_length=32, default="local")
    event_key = models.CharField(max_length=128)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["tenant", "event_key"], name="unique_tenant_contact_event")]
        indexes = [models.Index(fields=["tenant", "member", "-occurred_at"])]


class Quarantine(models.Model):
    tenant = models.ForeignKey(Tenant, on_delete=models.PROTECT, related_name="quarantines")
    run = models.ForeignKey(IngestionRun, on_delete=models.PROTECT, related_name="quarantines", null=True, blank=True)
    reason_code = models.CharField(max_length=80)
    record_type = models.CharField(max_length=20)
    safe_reference = models.CharField(max_length=128, blank=True)
    review_status = models.CharField(max_length=20, default="pending")
    created_at = models.DateTimeField(auto_now_add=True)
