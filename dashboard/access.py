"""Shared access control for the admin portal."""

from __future__ import annotations

import functools

from django.contrib.auth.mixins import AccessMixin
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.urls import reverse_lazy

from dashboard.permissions import PERMISSIONS, ROLE_PERMISSIONS

# Default permission of the existing store screens, by view module.
_MODULE_PERMISSION = {
    "dashboard.views.catalog": "store_manage",
    "dashboard.views.cms": "store_manage",
    "dashboard.views.marketing": "store_manage",
    "dashboard.views.orders": "orders_manage",
    "dashboard.views.returns": "orders_manage",
    "dashboard.views.reports": "reports_view",
    "dashboard.views.customers": "customers_view",
    "indiapost.views": "orders_manage",
    "reports.views": "reports_view",
}


def admin_permissions(user) -> set[str]:
    """Every administrative permission the user holds (cached per request on the user object)."""
    if user is None or not user.is_authenticated or not user.is_active:
        return set()
    cached = getattr(user, "_admin_permissions", None)
    if cached is not None:
        return cached
    if user.is_superuser:
        held = set(PERMISSIONS)
    else:
        held = set()
        for name in user.groups.values_list("name", flat=True):
            held |= ROLE_PERMISSIONS.get(name, set())
        held |= {code for code in PERMISSIONS if user.has_perm(f"dashboard.{code}")}
    user._admin_permissions = held
    return held


def has_admin_perm(user, permission: str) -> bool:
    return permission in admin_permissions(user)


def user_can_access_dashboard(user) -> bool:
    return bool(admin_permissions(user))


def _check(request, permission: str | None) -> None:
    allowed = has_admin_perm(request.user, permission) if permission else user_can_access_dashboard(request.user)
    if not allowed:
        if user_can_access_dashboard(request.user):
            from audit import services as audit

            audit.record(action="security.permission_denied", request=request, reason=f"{permission}: {request.path}")
        raise PermissionDenied("You do not have permission for this action.")


class DashboardAccessMixin(AccessMixin):
    """Gate class-based admin views behind a permission."""

    login_url = reverse_lazy("dashboard:login")
    required_permission: str | None = None

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        _check(request, self.required_permission or _MODULE_PERMISSION.get(type(self).__module__))
        return super().dispatch(request, *args, **kwargs)


def dashboard_required(view_func=None, *, permission: str | None = None, log_read: str = ""):
    """
    Decorator for function views: ``@dashboard_required`` or ``@dashboard_required(permission=...)``.

    ``log_read`` names the kind of record a page shows (for example ``"members.member"``). Opening it is then
    written to the audit trail with who, when and from where, because looking at personal or financial data
    is an access worth being able to answer for.
    """

    def decorate(func):
        required = permission or _MODULE_PERMISSION.get(func.__module__)

        @functools.wraps(func)
        def wrapper(request, *args, **kwargs):
            if not request.user.is_authenticated:
                return redirect_to_login(request.get_full_path(), login_url=str(reverse_lazy("dashboard:login")))
            _check(request, required)
            if log_read and request.method in ("GET", "HEAD"):
                from audit import services as audit

                audit.record(
                    action="data.viewed",
                    entity_ref=(log_read, kwargs.get("pk", "")),
                    reason=request.get_full_path()[:200],
                    request=request,
                )
            return func(request, *args, **kwargs)

        return wrapper

    return decorate(view_func) if view_func else decorate


def require_admin(permission: str, *, log_read: str = ""):
    return dashboard_required(permission=permission, log_read=log_read)
