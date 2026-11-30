"""Who may see an order: its owner, order staff, the placing browser, or a signed link."""

from __future__ import annotations

from django.core import signing
from django.http import Http404, HttpRequest

from orders.models import Order

_SALT = "orders.access"
_SESSION_KEY = "owned_orders"
TOKEN_MAX_AGE = 60 * 60 * 24 * 30


def access_token(order: Order) -> str:
    return signing.dumps(order.pk, salt=_SALT)


def remember_order(request: HttpRequest, order: Order) -> None:
    owned = request.session.get(_SESSION_KEY, [])
    if order.pk not in owned:
        request.session[_SESSION_KEY] = [*owned, order.pk][-20:]


def can_view_order(request: HttpRequest, order: Order) -> bool:
    user = request.user
    if user.is_authenticated:
        if order.customer_profile and order.customer_profile.user_id == user.pk:
            return True
        from dashboard.access import has_admin_perm

        if has_admin_perm(user, "orders_manage"):
            return True
    if order.pk in request.session.get(_SESSION_KEY, []):
        return True
    token = request.GET.get("t", "")
    if token:
        try:
            return signing.loads(token, salt=_SALT, max_age=TOKEN_MAX_AGE) == order.pk
        except signing.BadSignature:
            return False
    return False


def get_viewable_order(request: HttpRequest, order_id: int) -> Order:
    """404 (not 403) so order numbers cannot be probed."""
    order = (
        Order.objects.select_related("customer_profile__user", "currency", "cart").filter(pk=order_id).first()
    )
    if order is None or not can_view_order(request, order):
        raise Http404("Order not found.")
    return order
