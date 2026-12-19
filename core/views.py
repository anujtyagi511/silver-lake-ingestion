from django.conf import settings
from django.db import connection
from django.http import JsonResponse
from django.views import View
from rest_framework.response import Response
from rest_framework.views import APIView

from core.models import CareManager, Claim, GoldenMember, IngestionRun, QuarantineRecord, SourceFeed, SourceRecord, TenantMembership
from core.permissions import IsFlowExportRole, IsMemberAccessRole, IsTenantOperator, get_single_membership
from core.serializers import (
    MemberLookupRequestSerializer,
    MemberResponseSerializer,
    MemberSearchRequestSerializer,
    MemberSearchResponseSerializer,
    WorklistMemberResponseSerializer,
    WorklistResponseSerializer,
    OutreachExportResponseSerializer,
)
from core.serializers_outcomes import OutcomeRequestSerializer, OutcomeResponseSerializer
from core.services.eligibility import contact_eligibility
from core.services.ingestion import IngestionValidationError, ingest_payload
from core.services.worklist import prioritized_members, scoped_worklist_queryset
from core.services.outcomes import OutcomeWriteError, persist_outcome
from core.services.export import export_page


class HealthView(View):
    def get(self, request):
        return JsonResponse({"status": "ok"})


class ReadinessView(View):
    def get(self, request):
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1")
                cursor.fetchone()
        except Exception:
            return JsonResponse({"status": "not_ready"}, status=503)
        return JsonResponse({"status": "ready"})


class ProtectedPingView(APIView):
    def get(self, request):
        return Response({"status": "ok"})


class IngestView(APIView):
    permission_classes = [IsTenantOperator]

    def post(self, request):
        if not isinstance(request.data, dict):
            return Response({"error": "invalid_request"}, status=400)
        record_type = request.data.get("record_type")
        source_slug = request.data.get("source")
        envelope = request.data.get("envelope")
        if record_type not in {SourceRecord.RecordType.MEMBER, SourceRecord.RecordType.CLAIM} or not isinstance(source_slug, str) or not isinstance(envelope, dict):
            return Response({"error": "invalid_request"}, status=400)
        membership = get_single_membership(request.user)
        if membership is None or membership.role != TenantMembership.Role.OPERATOR:
            return Response({"error": "ambiguous_or_missing_tenant_scope"}, status=403)
        source = SourceFeed.objects.filter(tenant=membership.tenant, slug=source_slug, is_active=True).first()
        if source is None:
            return Response({"error": "source_not_authorized"}, status=403)
        try:
            result = ingest_payload(tenant=membership.tenant, source=source, record_type=record_type, payload=envelope)
        except IngestionValidationError:
            return Response({"error": "invalid_envelope"}, status=400)
        return Response(result.as_dict(), status=400 if result.failed else 200)


class NoStoreAPIView(APIView):
    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        response["Cache-Control"] = "no-store"
        return response


class StatusView(NoStoreAPIView):
    """Authenticated aggregate-only operational status; never returns member data."""

    permission_classes = [IsTenantOperator]

    def get(self, request):
        membership = get_single_membership(request.user)
        if membership is None or membership.role != TenantMembership.Role.OPERATOR:
            return Response({"error": "ambiguous_or_missing_tenant_scope"}, status=403)
        tenant = membership.tenant
        last_run = IngestionRun.objects.filter(tenant=tenant).order_by("-started_at").first()
        eligible_worklist_count = len(prioritized_members(GoldenMember.objects.filter(tenant=tenant)))
        return Response({
            "counts": {
                "members": GoldenMember.objects.filter(tenant=tenant).count(),
                "care_managers": CareManager.objects.filter(tenant=tenant).count(),
                "claims": Claim.objects.filter(tenant=tenant).count(),
                "outcomes": tenant.contact_outcomes.count(),
                "eligible_worklist_members": eligible_worklist_count,
                "ingestion_runs": IngestionRun.objects.filter(tenant=tenant).count(),
                "quarantine_records": QuarantineRecord.objects.filter(tenant=tenant).count(),
            },
            "last_ingestion": None if last_run is None else {
                "status": last_run.status,
                "started_at": last_run.started_at,
                "finished_at": last_run.finished_at,
            },
        })


def member_response_data(member):
    return {
        "mbr_id": member.mbr_id,
        "source": member.source_feed.slug,
        "first_name": member.first_name,
        "last_name": member.last_name,
        "birth_year": member.birth_year,
        "sex": member.sex,
        "phone": member.phone,
        "preferred_language": member.preferred_language,
        "risk_tier": member.risk_tier,
        "open_gaps": member.open_gaps,
        "care_manager": member.care_manager.name if member.care_manager else None,
        "last_contact_at": member.last_contact_at,
        "last_contact_outcome": member.last_contact_outcome,
        "enrollment_status": member.enrollment_status,
        "contact_eligibility": contact_eligibility(member),
    }


class MemberLookupView(NoStoreAPIView):
    permission_classes = [IsMemberAccessRole]

    def post(self, request):
        serializer = MemberLookupRequestSerializer(data=request.data)
        if not serializer.is_valid():
            return Response({"error": "invalid_request"}, status=400)
        membership = get_single_membership(request.user)
        if membership is None:
            return Response({"error": "ambiguous_or_missing_tenant_scope"}, status=403)
        queryset = GoldenMember.objects.filter(tenant=membership.tenant, retired_at__isnull=True)
        if membership.role != TenantMembership.Role.OPERATOR:
            if membership.care_manager_id is None:
                return Response({"error": "care_manager_scope_required"}, status=403)
            queryset = queryset.filter(care_manager_id=membership.care_manager_id)
        if serializer.validated_data.get("source"):
            queryset = queryset.filter(source_feed__slug=serializer.validated_data["source"])
        members = list(queryset.select_related("source_feed", "care_manager").filter(mbr_id=serializer.validated_data["mbr_id"]))
        if not members:
            return Response({"error": "member_not_found"}, status=404)
        if len(members) > 1:
            return Response({"error": "ambiguous_member_identity"}, status=409)
        return Response(MemberResponseSerializer(member_response_data(members[0])).data)


class MemberSearchView(NoStoreAPIView):
    permission_classes = [IsMemberAccessRole]

    def post(self, request):
        serializer = MemberSearchRequestSerializer(data=request.data)
        if not serializer.is_valid():
            return Response({"error": "invalid_request"}, status=400)
        membership = get_single_membership(request.user)
        if membership is None:
            return Response({"error": "ambiguous_or_missing_tenant_scope"}, status=403)
        manager_name = serializer.validated_data.get("care_manager")
        if membership.role != TenantMembership.Role.OPERATOR:
            if membership.care_manager_id is None:
                return Response({"error": "care_manager_scope_required"}, status=403)
            if manager_name and manager_name != membership.care_manager.name:
                return Response({"error": "care_manager_scope_forbidden"}, status=403)
            manager_name = membership.care_manager.name
        queryset = GoldenMember.objects.filter(tenant=membership.tenant, retired_at__isnull=True)
        if manager_name:
            queryset = queryset.filter(care_manager__name=manager_name)
        queryset = queryset.select_related("source_feed", "care_manager").order_by("mbr_id", "source_feed__slug", "id")
        page = serializer.validated_data["page"]
        page_size = serializer.validated_data["page_size"]
        count = queryset.count()
        members = queryset[(page - 1) * page_size:page * page_size]
        data = {
            "count": count,
            "page": page,
            "page_size": page_size,
            "results": [member_response_data(member) for member in members],
        }
        return Response(MemberSearchResponseSerializer(data).data)


class WorklistView(NoStoreAPIView):
    permission_classes = [IsMemberAccessRole]

    def post(self, request):
        serializer = MemberSearchRequestSerializer(data=request.data)
        if not serializer.is_valid():
            return Response({"error": "invalid_request"}, status=400)
        membership = get_single_membership(request.user)
        if membership is None:
            return Response({"error": "ambiguous_or_missing_tenant_scope"}, status=403)
        queryset, scope_error = scoped_worklist_queryset(membership, serializer.validated_data.get("care_manager"))
        if scope_error:
            return Response({"error": scope_error}, status=403)
        members = prioritized_members(queryset)
        page = serializer.validated_data["page"]
        page_size = serializer.validated_data["page_size"]
        start = (page - 1) * page_size
        page_members = members[start:start + page_size]
        results = []
        for member in page_members:
            eligibility = contact_eligibility(member)
            results.append({
                "mbr_id": member.mbr_id,
                "source": member.source_feed.slug,
                "first_name": member.first_name,
                "last_name": member.last_name,
                "phone": member.phone,
                "care_manager": member.care_manager.name if member.care_manager else None,
                "risk_tier": member.risk_tier,
                "open_gaps": member.open_gaps,
                "last_contact_at": member.last_contact_at,
                "last_contact_outcome": member.last_contact_outcome,
                "eligible_for_outreach": eligibility["eligible_for_outreach"],
                "allowed_channels": eligibility["allowed_channels"],
            })
        data = {"count": len(members), "page": page, "page_size": page_size, "results": results}
        return Response(WorklistResponseSerializer(data).data)


class OutcomeView(NoStoreAPIView):
    permission_classes = [IsMemberAccessRole]

    def post(self, request):
        serializer = OutcomeRequestSerializer(data=request.data)
        idempotency_key = (request.headers.get("Idempotency-Key") or "").strip()
        if not serializer.is_valid() or not idempotency_key or len(idempotency_key) > 128:
            return Response({"error": "invalid_request"}, status=400)
        membership = get_single_membership(request.user)
        if membership is None:
            return Response({"error": "ambiguous_or_missing_tenant_scope"}, status=403)
        if membership.role not in {TenantMembership.Role.CARE_MANAGER, TenantMembership.Role.AGENT} or membership.care_manager_id is None:
            return Response({"error": "care_manager_scope_required"}, status=403)
        source = SourceFeed.objects.filter(tenant=membership.tenant, slug=serializer.validated_data["source"]).first()
        if source is None:
            return Response({"error": "source_not_found"}, status=404)
        values = serializer.validated_data
        try:
            result = persist_outcome(
                membership=membership,
                actor=request.user,
                source=source,
                mbr_id=values["mbr_id"],
                outcome=values["outcome"],
                occurred_at=values["occurred_at"],
                channel=values.get("channel"),
                idempotency_key=idempotency_key,
            )
        except OutcomeWriteError as exc:
            return Response({"error": exc.code}, status=exc.status)
        return Response(OutcomeResponseSerializer(result.outcome).data, status=200)


class OutreachExportView(NoStoreAPIView):
    permission_classes = [IsFlowExportRole]

    def get(self, request):
        if not settings.OUTREACH_EXPORT_ENABLED:
            return Response({"error": "outreach_export_disabled"}, status=404)
        membership = get_single_membership(request.user)
        if membership is None or membership.role != TenantMembership.Role.FLOW_EXPORT:
            return Response({"error": "ambiguous_or_missing_tenant_scope"}, status=403)
        try:
            limit = min(max(int(request.query_params.get("limit", "100")), 1), 500)
        except ValueError:
            return Response({"error": "invalid_request"}, status=400)
        try:
            events, next_cursor = export_page(
                tenant=membership.tenant,
                cursor=request.query_params.get("cursor"),
                limit=limit,
            )
        except ValueError as exc:
            return Response({"error": str(exc)}, status=410 if str(exc) == "cursor_expired" else 400)
        data = {"events": events, "next_cursor": next_cursor, "has_more": len(events) == limit}
        return Response(OutreachExportResponseSerializer(data).data)
