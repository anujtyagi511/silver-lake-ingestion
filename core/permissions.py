from rest_framework.permissions import BasePermission

from .models import TenantMembership


class IsTenantOperator(BasePermission):
    message = "Operator authorization required."

    def has_permission(self, request, view):
        return request.user.is_authenticated and TenantMembership.objects.filter(
            user=request.user, role=TenantMembership.Role.OPERATOR,
        ).exists()
