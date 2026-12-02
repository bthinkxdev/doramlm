"""Write operations and business rules for the orders app."""

from __future__ import annotations

from typing import Optional

from django.contrib.auth.models import User
from django.db import transaction
from django.utils import timezone

from audit import services as audit
from core import meta_pixel
from core.db import next_sequence_value
from events.services import publish
from orders.exceptions import InvalidOrderStatusTransitionError, OrderNotEditableError
from orders.models import Order, OrderStatus, OrderStatusHistory, PaymentState
from orders.signals import order_status_changed

import logging

logger = logging.getLogger(__name__)

#Address edits are blocked once the order is physically with the courier or
#resolved — editing our snapshot at that point wouldn't redirect the actual
#shipment and would mislead an admin into thinking it did.
ADDRESS_EDITABLE_STATUSES: frozenset[str] = frozenset({
    OrderStatus.CHECKOUT_PENDING,
    OrderStatus.PLACED_COD,
    OrderStatus.CONFIRMED,
    OrderStatus.READY_TO_SHIP,
})

#Admin-manual transitions only. Courier tracking updates
#always call transition_order_status with force=True, so they are never limited by
#this map — PICKED_UP / IN_TRANSIT / OUT_FOR_DELIVERY / DELIVERED are reachable only
#through the courier, never listed here, so an admin can never select them from the
#dashboard's transition dropdown (which is built from this same map).
ALLOWED_STATUS_TRANSITIONS: dict[str, set[str]] = {
    OrderStatus.CHECKOUT_PENDING: {OrderStatus.CONFIRMED, OrderStatus.CANCELLED, OrderStatus.PAID_UNFULFILLED},
    OrderStatus.PAID_UNFULFILLED: {OrderStatus.CONFIRMED, OrderStatus.CANCELLED, OrderStatus.REFUNDED},
    OrderStatus.PLACED_COD: {OrderStatus.CONFIRMED, OrderStatus.CANCELLED},
    OrderStatus.CONFIRMED: {OrderStatus.READY_TO_SHIP, OrderStatus.CANCELLED},
    OrderStatus.READY_TO_SHIP: {OrderStatus.CANCELLED},
    OrderStatus.PICKED_UP: set(),
    OrderStatus.IN_TRANSIT: set(),
    OrderStatus.OUT_FOR_DELIVERY: set(),
    OrderStatus.DELIVERED: {OrderStatus.REFUNDED},
    OrderStatus.CANCELLED: {OrderStatus.REFUNDED},
    OrderStatus.REFUNDED: set(),
}

#Fulfillment rank used by courier updates to reject out-of-order/backward scan
#events (e.g. a stale "in transit" push arriving after "delivered" already landed).
#CANCELLED/REFUNDED are absorbing states and intentionally excluded — a courier
#RTO/cancel can legitimately happen from any rank.
ORDER_STATUS_RANK: dict[str, int] = {
    OrderStatus.CONFIRMED: 1,
    OrderStatus.READY_TO_SHIP: 2,
    OrderStatus.PICKED_UP: 3,
    OrderStatus.IN_TRANSIT: 4,
    OrderStatus.OUT_FOR_DELIVERY: 5,
    OrderStatus.DELIVERED: 6,
}

#Statuses that represent a real, uncancelled sale — for revenue/order-count
#reporting (reports.services, reports.selectors, dashboard.selectors). Deliberately
#an include-list, not an exclude-list: CHECKOUT_PENDING/PLACED_COD haven't converted
#to a sale yet (nothing paid or confirmed), CANCELLED/REFUNDED had the sale reversed.
#An include-list also means a future new status defaults to NOT counting as revenue
#until someone deliberately adds it here, rather than silently counting by default.
REVENUE_ORDER_STATUSES: frozenset[str] = frozenset(ORDER_STATUS_RANK.keys())


def _first_sqlite_order_number() -> int:
    """Continue after existing orders; PostgreSQL does the same in migration 0018."""
    numbers = Order.objects.filter(order_number__startswith="#").values_list("order_number", flat=True)
    return max([3000, *(int(number[1:]) + 1 for number in numbers if number[1:].isdigit())])


def generate_order_number() -> str:
    """Next order number from a database sequence, so concurrent checkouts never collide."""
    return f"#{next_sequence_value('orders_order_number_seq', sqlite_start=_first_sqlite_order_number)}"


@transaction.atomic
def transition_order_status(
    *,
    order: Order,
    new_status: str,
    actor: Optional[User] = None,
    note: str = "",
    send_notifications: bool = True,
    force: bool = False,
    restock: bool = True,
) -> Order:
    """
    Validate and apply an order status transition.

    Writes ``OrderStatusHistory`` atomically and emits ``order_status_changed``.
    Notifications listen to the signal — this service never calls them directly.
    """
    # Concurrent callers (admin, courier webhook, payment) serialise on the order row.
    current = Order.objects.select_for_update().filter(pk=order.pk).values("order_status", "success_at").first()
    if current:
        order.order_status = current["order_status"]
        order.success_at = current["success_at"]
    old_status = order.order_status
    if new_status == old_status:
        return order
    if new_status == OrderStatus.REFUNDED and not force and order.payment_state != PaymentState.REFUNDED:
        raise InvalidOrderStatusTransitionError("Record the refund first; the order updates automatically.")

    if not force:
        allowed = ALLOWED_STATUS_TRANSITIONS.get(old_status, set())
        if new_status not in allowed:
            raise InvalidOrderStatusTransitionError(
                f"Cannot transition order from {old_status} to {new_status}."
            )

    order.order_status = new_status
    update_fields = ["order_status", "updated_at"]

    #First time this order becomes a real sale (online payment confirmed, or an
    #existing CHECKOUT_PENDING order switched to COD) — record it once. Direct COD
    #creation sets this itself at Order.objects.create() time instead, since that
    #path never calls this function. Guarded by "is None" because these statuses are
    #one-directional per ALLOWED_STATUS_TRANSITIONS, but staying idempotent costs
    #nothing and protects against a future transition map change re-entering them.
    became_sale = False
    if new_status in (OrderStatus.CONFIRMED, OrderStatus.PLACED_COD, OrderStatus.PAID_UNFULFILLED):
        if order.success_at is None:
            order.success_at = timezone.now()
            update_fields.append("success_at")
            became_sale = True

    if new_status == OrderStatus.CONFIRMED:
        #at the exact moment the order is confirmed, lock in the active shipping carrier from settings
        #guard: if the order already has an active waybill or barcode, never overwrite its locked carrier
        has_waybill = hasattr(order, "delhivery_shipment") and getattr(order.delhivery_shipment, "waybill_number", None)
        has_barcode = hasattr(order, "indiapost_shipment") and getattr(order.indiapost_shipment, "barcode_number", None)
        has_shipnext = hasattr(order, "shipnext_shipment") and order.shipnext_shipment.is_sent
        if not (has_waybill or has_barcode or has_shipnext):
            from core.models import SiteSettings
            site_settings = SiteSettings.objects.first()
            carrier = getattr(site_settings, "shipping_carrier", "indiapost") or "indiapost"
            order.delivery_partner = carrier
            if "delivery_partner" not in update_fields:
                update_fields.append("delivery_partner")

    order.save(update_fields=update_fields)

    if became_sale:
        #server-side Meta Purchase — covers customers who never return to the confirmation
        #page (closed tab after paying, webhook-confirmed payment)
        meta_pixel.dispatch_purchase_event(order)

    OrderStatusHistory.objects.create(
        order=order,
        from_status=old_status,
        to_status=new_status,
        changed_by=actor,
        note=note,
    )

    order_status_changed.send(
        sender=Order,
        order=order,
        old_status=old_status,
        new_status=new_status,
        send_notifications=send_notifications,
    )

    if new_status == OrderStatus.CONFIRMED:
        from orders.plugins import order_confirmed_registry

        transaction.on_commit(lambda: order_confirmed_registry.execute_plugins(order), robust=True)

        # COD orders already alerted the admin at creation (PLACED_COD): only notify here the
        # first time an order becomes real.
        if old_status in (OrderStatus.CHECKOUT_PENDING, OrderStatus.PAID_UNFULFILLED):
            from catalog.services import adjust_stock

            for item in order.items.order_by("product_id", "variant_id"):
                adjust_stock(
                    target=item.variant or item.product,
                    delta=-item.quantity,
                    reason=f"order_confirmed:{order.order_number}",
                    order=order,
                )
            from notifications.tasks import dispatch_new_order_admin_notification

            transaction.on_commit(
                lambda: dispatch_new_order_admin_notification.delay(order_id=order.pk), robust=True
            )

    if new_status == OrderStatus.CANCELLED:
        _close_unpaid(order)

    # Stock is taken once (COD placement, or confirmation) and given back at most once: the
    # inventory movements of the order bound what can be returned.
    if restock:
        if new_status == OrderStatus.CANCELLED and old_status not in (
            OrderStatus.CHECKOUT_PENDING,
            OrderStatus.PAID_UNFULFILLED,
        ):
            _restock_order_items(order, reason=f"order_cancelled:{order.order_number}")
        elif new_status == OrderStatus.REFUNDED and old_status == OrderStatus.DELIVERED:
            _restock_order_items(order, reason=f"order_refunded:{order.order_number}")

    return order


def _close_unpaid(order: Order) -> None:
    """Side effects of cancellation. Money already received stays on record until refunded."""
    from catalog.services import release_inventory_reservations
    from payments.models import PaymentStatus
    from tokens import services as tokens

    release_inventory_reservations(order=order)
    order.payment_transactions.filter(status__in=[PaymentStatus.PENDING, PaymentStatus.AUTHORIZED]).update(
        status=PaymentStatus.CANCELLED
    )
    tokens.release_redemption(order)
    if order.paid_at:
        publish("order.cancelled", {"order_id": order.pk}, dedupe_key=f"cancelled:{order.pk}")


def _restock_order_items(order: Order, *, reason: str) -> None:
    from catalog.services import restock_order

    restock_order(order, reason=reason)


@transaction.atomic
def cancel_stale_pending_orders(*, older_than_hours: int = 24) -> int:
    """Close abandoned online checkouts so their token reservations are released."""
    from datetime import timedelta

    cutoff = timezone.now() - timedelta(hours=older_than_hours)
    stale = Order.objects.filter(
        order_status=OrderStatus.CHECKOUT_PENDING,
        updated_at__lt=cutoff,
        token_redemption__status="reserved",
    )
    count = 0
    for order in stale:
        transition_order_status(
            order=order,
            new_status=OrderStatus.CANCELLED,
            note="Payment not completed in time",
            send_notifications=False,
        )
        count += 1
    return count


@transaction.atomic
def update_order_delivery_address(
    *, order: Order, data: dict[str, str], actor: Optional[User] = None, reason: str = ""
) -> Order:
    """
    Update an order's frozen ``delivery_address_snapshot`` with admin-edited
    values.

    Raises:
        OrderNotEditableError: When the order has already shipped or is resolved.
    """
    if order.order_status not in ADDRESS_EDITABLE_STATUSES:
        raise OrderNotEditableError(
            f"Delivery address can no longer be edited — order is {order.get_order_status_display()}."
        )

    snapshot = dict(order.delivery_address_snapshot or {})
    previous = {key: snapshot.get(key) for key in data}
    snapshot.update(data)
    order.delivery_address_snapshot = snapshot
    order.save(update_fields=["delivery_address_snapshot", "updated_at"])
    audit.record(action="order.address_changed", actor=actor, entity=order, before=previous, after=data, reason=reason)
    logger.info(
        "Delivery address updated for order %s by %s",
        order.order_number, actor if actor else "system",
    )
    return order


@transaction.atomic
def claim_guest_orders(profile) -> int:
    """Attach guest orders to a customer who has just proved ownership of the order's email."""
    email = (profile.user.email or "").strip().lower()
    if not email:
        return 0
    return Order.objects.filter(customer_profile__isnull=True, delivery_address_snapshot__email=email).update(
        customer_profile=profile
    )
