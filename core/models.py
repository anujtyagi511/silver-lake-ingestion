import uuid

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q


class TenantConsistencyMixin:
    def save(self, *args, **kwargs):
        self.full_clean(validate_unique=False, validate_constraints=False)
        return super().save(*args, **kwargs)


class Tenant(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    slug = models.SlugField(max_length=80, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["slug"]

    def __str__(self):
        return self.slug


class SourceFeed(models.Model):
    tenant = models.ForeignKey(Tenant, on_delete=models.PROTECT, related_name="source_feeds")
    slug = models.SlugField(max_length=80)
    display_name = models.CharField(max_length=160)
    is_active = models.BooleanField(default=True)
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["tenant", "slug"], name="unique_feed_per_tenant")]
        indexes = [models.Index(fields=["tenant", "is_active"])]
        ordering = ["tenant", "slug"]

    def __str__(self):
        return f"{self.tenant.slug}:{self.slug}"


class CareManager(models.Model):
    tenant = models.ForeignKey(Tenant, on_delete=models.PROTECT, related_name="care_managers")
    name = models.CharField(max_length=160)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["tenant", "name"], name="unique_care_manager_per_tenant")]
        indexes = [models.Index(fields=["tenant", "name"])]
        ordering = ["tenant", "name"]

    def __str__(self):
        return self.name


class TenantMembership(TenantConsistencyMixin, models.Model):
    class Role(models.TextChoices):
        OPERATOR = "operator", "Operator"
        CARE_MANAGER = "care_manager", "Care manager"
        AGENT = "agent", "Agent"
        FLOW_EXPORT = "flow_export", "Flow export"

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="tenant_memberships")
    tenant = models.ForeignKey(Tenant, on_delete=models.PROTECT, related_name="memberships")
    role = models.CharField(max_length=20, choices=Role.choices)
    care_manager = models.ForeignKey(CareManager, on_delete=models.PROTECT, related_name="memberships", null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "tenant"], name="unique_user_tenant_membership")]
        indexes = [models.Index(fields=["tenant", "role"])]

    def clean(self):
        if self.care_manager_id and self.care_manager.tenant_id != self.tenant_id:
            raise ValidationError({"care_manager": "Care manager must belong to the membership tenant."})


class IngestionRun(TenantConsistencyMixin, models.Model):
    class Status(models.TextChoices):
        RUNNING = "running", "Running"
        COMPLETED = "completed", "Completed"
        FAILED = "failed", "Failed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(Tenant, on_delete=models.PROTECT, related_name="ingestion_runs")
    source_feed = models.ForeignKey(SourceFeed, on_delete=models.PROTECT, related_name="ingestion_runs")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.RUNNING)
    started_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    received_count = models.PositiveIntegerField(default=0)
    applied_count = models.PositiveIntegerField(default=0)
    duplicate_count = models.PositiveIntegerField(default=0)
    stale_count = models.PositiveIntegerField(default=0)
    quarantined_count = models.PositiveIntegerField(default=0)

    class Meta:
        indexes = [models.Index(fields=["tenant", "-started_at"]), models.Index(fields=["tenant", "status"])]

    def clean(self):
        if self.source_feed_id and self.source_feed.tenant_id != self.tenant_id:
            raise ValidationError({"source_feed": "Source feed must belong to the run tenant."})


class SourceRecord(TenantConsistencyMixin, models.Model):
    class RecordType(models.TextChoices):
        MEMBER = "member", "Member"
        CLAIM = "claim", "Claim"

    tenant = models.ForeignKey(Tenant, on_delete=models.PROTECT, related_name="source_records")
    source_feed = models.ForeignKey(SourceFeed, on_delete=models.PROTECT, related_name="source_records")
    ingestion_run = models.ForeignKey(IngestionRun, on_delete=models.PROTECT, related_name="source_records", null=True, blank=True)
    record_type = models.CharField(max_length=20, choices=RecordType.choices)
    fingerprint = models.CharField(max_length=64)
    payload = models.JSONField()
    snapshot_date = models.DateField(null=True, blank=True)
    received_at = models.DateTimeField(auto_now_add=True)
    status = models.CharField(max_length=20, default="accepted")

    class Meta:
        constraints = [models.UniqueConstraint(fields=["tenant", "source_feed", "record_type", "fingerprint"], name="unique_source_record_fingerprint")]
        indexes = [models.Index(fields=["tenant", "source_feed", "record_type"]), models.Index(fields=["tenant", "-received_at"])]

    def clean(self):
        if self.source_feed_id and self.source_feed.tenant_id != self.tenant_id:
            raise ValidationError({"source_feed": "Source feed must belong to the record tenant."})
        if self.ingestion_run_id and self.ingestion_run.tenant_id != self.tenant_id:
            raise ValidationError({"ingestion_run": "Ingestion run must belong to the record tenant."})


class GoldenMember(TenantConsistencyMixin, models.Model):
    class Sex(models.TextChoices):
        FEMALE = "F", "Female"
        MALE = "M", "Male"

    class EnrollmentStatus(models.TextChoices):
        ACTIVE = "active", "Active"
        PENDING = "pending", "Pending"
        DECEASED = "deceased", "Deceased"

    class ContactOutcome(models.TextChoices):
        NO_ANSWER = "no_answer", "No answer"
        WRONG_NUMBER = "wrong_number", "Wrong number"
        VOICEMAIL = "voicemail", "Voicemail"
        REACHED = "reached", "Reached"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(Tenant, on_delete=models.PROTECT, related_name="members")
    source_feed = models.ForeignKey(SourceFeed, on_delete=models.PROTECT, related_name="members")
    mbr_id = models.CharField(max_length=160)
    first_name = models.CharField(max_length=160)
    last_name = models.CharField(max_length=160)
    birth_year = models.PositiveSmallIntegerField(null=True, blank=True)
    sex = models.CharField(max_length=16, choices=Sex.choices)
    phone = models.CharField(max_length=64, blank=True)
    preferred_language = models.CharField(max_length=32)
    risk_tier = models.PositiveSmallIntegerField(null=True, blank=True)
    open_gaps = models.JSONField(default=list, blank=True)
    care_manager = models.ForeignKey(CareManager, on_delete=models.PROTECT, related_name="members", null=True, blank=True)
    last_contact_at = models.DateTimeField(null=True, blank=True)
    last_contact_outcome = models.CharField(max_length=32, choices=ContactOutcome.choices, null=True, blank=True)
    contact_prefs = models.JSONField(default=dict)
    enrollment_status = models.CharField(max_length=32, choices=EnrollmentStatus.choices)
    field_provenance = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    retired_at = models.DateTimeField(null=True, blank=True)
    retirement_reason = models.CharField(max_length=32, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["tenant", "source_feed", "mbr_id"], name="unique_tenant_feed_member"),
            models.CheckConstraint(condition=Q(risk_tier__isnull=True) | Q(risk_tier__gte=1, risk_tier__lte=4), name="member_risk_tier_1_to_4"),
        ]
        indexes = [
            models.Index(fields=["tenant", "source_feed", "mbr_id"]),
            models.Index(fields=["tenant", "care_manager", "enrollment_status"]),
            models.Index(fields=["tenant", "enrollment_status", "risk_tier"]),
            models.Index(fields=["tenant", "care_manager", "risk_tier", "last_contact_at"]),
            models.Index(fields=["tenant", "retired_at"]),
        ]

    def clean(self):
        if self.source_feed_id and self.source_feed.tenant_id != self.tenant_id:
            raise ValidationError({"source_feed": "Source feed must belong to the member tenant."})
        if self.care_manager_id and self.care_manager.tenant_id != self.tenant_id:
            raise ValidationError({"care_manager": "Care manager must belong to the member tenant."})


class ContactOutcome(TenantConsistencyMixin, models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(Tenant, on_delete=models.PROTECT, related_name="contact_outcomes")
    member = models.ForeignKey(GoldenMember, on_delete=models.PROTECT, related_name="contact_outcomes")
    care_manager = models.ForeignKey(CareManager, on_delete=models.PROTECT, related_name="contact_outcomes", null=True, blank=True)
    occurred_at = models.DateTimeField()
    outcome = models.CharField(max_length=32, choices=GoldenMember.ContactOutcome.choices)
    channel = models.CharField(max_length=32, blank=True)
    actor = models.ForeignKey(User, on_delete=models.PROTECT, null=True, blank=True, related_name="contact_outcomes")
    origin = models.CharField(max_length=32, default="local")
    operation = models.CharField(max_length=32, default="contact_outcome")
    event_key = models.CharField(max_length=128)
    idempotency_key = models.CharField(max_length=128, null=True, blank=True)
    payload_fingerprint = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["tenant", "event_key"], name="unique_tenant_contact_event"),
            models.UniqueConstraint(fields=["tenant", "actor", "operation", "idempotency_key"], condition=Q(idempotency_key__isnull=False), name="unique_tenant_contact_idempotency_key"),
            models.CheckConstraint(condition=Q(idempotency_key__isnull=True) | Q(actor__isnull=False), name="contact_idempotency_requires_actor"),
        ]
        indexes = [models.Index(fields=["tenant", "member", "-occurred_at"]), models.Index(fields=["tenant", "-created_at"])]

    def clean(self):
        if self.member_id and self.member.tenant_id != self.tenant_id:
            raise ValidationError({"member": "Member must belong to the outcome tenant."})
        if self.care_manager_id and self.care_manager.tenant_id != self.tenant_id:
            raise ValidationError({"care_manager": "Care manager must belong to the outcome tenant."})


class Claim(TenantConsistencyMixin, models.Model):
    tenant = models.ForeignKey(Tenant, on_delete=models.PROTECT, related_name="claims")
    source_feed = models.ForeignKey(SourceFeed, on_delete=models.PROTECT, related_name="claims")
    member = models.ForeignKey(GoldenMember, on_delete=models.PROTECT, related_name="claims", null=True, blank=True)
    source_mbr_id = models.CharField(max_length=160)
    code = models.CharField(max_length=80)
    note = models.TextField(blank=True)
    received_date = models.DateField()
    service_date = models.DateField()
    fingerprint = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["tenant", "source_feed", "fingerprint"], name="unique_tenant_feed_claim_fingerprint")]
        indexes = [models.Index(fields=["tenant", "source_feed", "source_mbr_id"]), models.Index(fields=["tenant", "member", "service_date"])]

    def clean(self):
        if self.source_feed_id and self.source_feed.tenant_id != self.tenant_id:
            raise ValidationError({"source_feed": "Source feed must belong to the claim tenant."})
        if self.member_id and self.member.tenant_id != self.tenant_id:
            raise ValidationError({"member": "Member must belong to the claim tenant."})


class MergeAudit(TenantConsistencyMixin, models.Model):
    tenant = models.ForeignKey(Tenant, on_delete=models.PROTECT, related_name="merge_audits")
    member = models.ForeignKey(GoldenMember, on_delete=models.PROTECT, related_name="merge_audits")
    source_record = models.ForeignKey(SourceRecord, on_delete=models.PROTECT, related_name="merge_audits", null=True, blank=True)
    decision_key = models.CharField(max_length=128)
    changed_fields = models.JSONField(default=dict)
    reason = models.CharField(max_length=160)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["tenant", "decision_key"], name="unique_tenant_merge_decision")]
        indexes = [models.Index(fields=["tenant", "member", "-created_at"])]

    def clean(self):
        if self.member_id and self.member.tenant_id != self.tenant_id:
            raise ValidationError({"member": "Member must belong to the audit tenant."})
        if self.source_record_id and self.source_record.tenant_id != self.tenant_id:
            raise ValidationError({"source_record": "Source record must belong to the audit tenant."})


class QuarantineRecord(TenantConsistencyMixin, models.Model):
    class ReviewStatus(models.TextChoices):
        PENDING = "pending", "Pending"
        REVIEWED = "reviewed", "Reviewed"
        REJECTED = "rejected", "Rejected"

    tenant = models.ForeignKey(Tenant, on_delete=models.PROTECT, related_name="quarantine_records")
    ingestion_run = models.ForeignKey(IngestionRun, on_delete=models.PROTECT, related_name="quarantine_records", null=True, blank=True)
    source_feed = models.ForeignKey(SourceFeed, on_delete=models.PROTECT, related_name="quarantine_records", null=True, blank=True)
    record_type = models.CharField(max_length=20)
    reason_code = models.CharField(max_length=80)
    safe_reference = models.CharField(max_length=128, blank=True)
    payload = models.JSONField(null=True, blank=True)
    review_status = models.CharField(max_length=20, choices=ReviewStatus.choices, default=ReviewStatus.PENDING)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=["tenant", "review_status"]), models.Index(fields=["tenant", "-created_at"])]

    def clean(self):
        if self.ingestion_run_id and self.ingestion_run.tenant_id != self.tenant_id:
            raise ValidationError({"ingestion_run": "Ingestion run must belong to the quarantine tenant."})
        if self.source_feed_id and self.source_feed.tenant_id != self.tenant_id:
            raise ValidationError({"source_feed": "Source feed must belong to the quarantine tenant."})


class OutreachExportEvent(TenantConsistencyMixin, models.Model):
    class Kind(models.TextChoices):
        UPSERT = "upsert", "Upsert"
        TOMBSTONE = "tombstone", "Tombstone"

    tenant = models.ForeignKey(Tenant, on_delete=models.PROTECT, related_name="outreach_export_events")
    sequence = models.BigIntegerField()
    event_key = models.CharField(max_length=160)
    kind = models.CharField(max_length=20, choices=Kind.choices)
    golden_member_id = models.UUIDField(null=True, blank=True)
    mbr_id = models.CharField(max_length=160)
    payload = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["tenant", "sequence"], name="unique_export_sequence_per_tenant"),
            models.UniqueConstraint(fields=["tenant", "event_key"], name="unique_export_event_key_per_tenant"),
        ]
        indexes = [models.Index(fields=["tenant", "sequence"]), models.Index(fields=["tenant", "created_at"])]

    def clean(self):
        if self.golden_member_id:
            member = GoldenMember.objects.filter(pk=self.golden_member_id).first()
            if member and member.tenant_id != self.tenant_id:
                raise ValidationError({"golden_member_id": "Member must belong to the event tenant."})
