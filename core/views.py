from django.db import connection
from django.http import JsonResponse
from django.views import View
from rest_framework.response import Response
from rest_framework.views import APIView

from core.models import SourceFeed, SourceRecord, TenantMembership
from core.permissions import IsTenantOperator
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
