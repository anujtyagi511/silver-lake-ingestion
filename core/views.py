from django.db import connection
from django.http import JsonResponse
from django.views import View
from rest_framework.response import Response
from rest_framework.views import APIView

from core.models import GoldenMember, SourceFeed, SourceRecord, TenantMembership
from core.permissions import IsMemberAccessRole, IsTenantOperator, get_single_membership
from core.serializers import (
    MemberLookupRequestSerializer,
    MemberResponseSerializer,
    MemberSearchRequestSerializer,
    MemberSearchResponseSerializer,
)
from core.services.eligibility import contact_eligibility
from core.services.ingestion import IngestionValidationError, ingest_payload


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
        membership = TenantMembership.objects.filter(user=request.user, role=TenantMembership.Role.OPERATOR).select_related("tenant").first()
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
        queryset = GoldenMember.objects.filter(tenant=membership.tenant)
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
        queryset = GoldenMember.objects.filter(tenant=membership.tenant)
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
