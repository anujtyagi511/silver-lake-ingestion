from rest_framework.permissions import BasePermission

from .models import TenantMembership


class IsTenantOperator(BasePermission):
    message = "Operator authorization required."

    def has_permission(self, request, view):
        return request.user.is_authenticated and TenantMembership.objects.filter(
            user=request.user, role=TenantMembership.Role.OPERATOR,
        ).exists()


class IsMemberAccessRole(BasePermission):
    message = "member_access_required"

    def has_permission(self, request, view):
        return request.user.is_authenticated and TenantMembership.objects.filter(
            user=request.user,
            role__in=[TenantMembership.Role.OPERATOR, TenantMembership.Role.CARE_MANAGER, TenantMembership.Role.AGENT],
        ).exists()


class IsFlowExportRole(BasePermission):
    message = "flow_export_authorization_required"

    def has_permission(self, request, view):
        return request.user.is_authenticated and TenantMembership.objects.filter(
            user=request.user, role=TenantMembership.Role.FLOW_EXPORT,
        ).exists()


def get_single_membership(user):
    memberships = list(
        TenantMembership.objects.filter(user=user)
        .select_related("tenant", "care_manager")
    )
    if len(memberships) != 1:
        return None
    return memberships[0]
