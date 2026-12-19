from django.db import connection
from django.http import JsonResponse
from django.views import View
from rest_framework.response import Response
from rest_framework.views import APIView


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
