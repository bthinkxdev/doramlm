"""Server-side authorisation for the API. Object ownership is enforced by member-scoped queries."""

from rest_framework.permissions import BasePermission

from dashboard.access import has_admin_perm
from members.models import Member


class IsMember(BasePermission):
    message = "This is available to members only."

    def has_permission(self, request, view) -> bool:
        if not request.user.is_authenticated:
            return False
        member = Member.objects.filter(user=request.user).first()
        if member is None or member.status == "terminated":
            return False
        request.member = member
        return True


def admin_permission(code: str) -> type[BasePermission]:
    class AdminPermission(BasePermission):
        message = "You do not have permission for this action."

        def has_permission(self, request, view) -> bool:
            return has_admin_perm(request.user, code)

    AdminPermission.__name__ = f"AdminPermission_{code}"
    return AdminPermission
