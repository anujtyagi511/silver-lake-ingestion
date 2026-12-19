from django.contrib import admin

from .models import CareManager, IngestionRun, QuarantineRecord, SourceFeed, Tenant, TenantMembership


@admin.register(Tenant)
class TenantAdmin(admin.ModelAdmin):
    list_display = ("slug", "created_at")
    readonly_fields = ("id", "created_at")


@admin.register(SourceFeed)
class SourceFeedAdmin(admin.ModelAdmin):
    list_display = ("tenant", "slug", "is_active", "created_at")
    list_filter = ("is_active", "tenant")
    readonly_fields = ("created_at",)


@admin.register(CareManager)
class CareManagerAdmin(admin.ModelAdmin):
    list_display = ("tenant", "name", "created_at")
    list_filter = ("tenant",)
    readonly_fields = ("created_at",)


@admin.register(TenantMembership)
class TenantMembershipAdmin(admin.ModelAdmin):
    list_display = ("tenant", "user", "role", "care_manager", "created_at")
    list_filter = ("tenant", "role")
    readonly_fields = ("created_at",)


@admin.register(IngestionRun)
class IngestionRunAdmin(admin.ModelAdmin):
    list_display = ("tenant", "source_feed", "status", "started_at", "received_count", "applied_count", "quarantined_count")
    list_filter = ("tenant", "status")
    readonly_fields = ("id", "started_at", "finished_at")


@admin.register(QuarantineRecord)
class QuarantineRecordAdmin(admin.ModelAdmin):
    list_display = ("tenant", "record_type", "reason_code", "review_status", "created_at")
    list_filter = ("tenant", "record_type", "review_status")
    readonly_fields = ("created_at",)
