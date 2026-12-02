"""Write operations and business rules for the catalog app."""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING, Union

from django.contrib.auth.models import User
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from accounts.models import CustomerProfile
from catalog.exceptions import InsufficientStockError
from catalog.models import (
    InventoryMovement,
    ModerationStatus,
    Product,
    ProductVariant,
    ReservationStatus,
    Review,
    StockReservation,
)

if TYPE_CHECKING:
    from orders.models import Order


@transaction.atomic
def adjust_stock(
    *,
    target: Union[Product, ProductVariant],
    delta: int,
    reason: str,
    order: Order | None = None,
    actor: User | None = None,
) -> Union[Product, ProductVariant]:
    """
    Atomically adjust stock using select_for_update to prevent race conditions.

    Params:
        target: Product or ProductVariant instance to adjust.
        delta: Positive or negative integer change.
        reason: Why the stock changed (kept on the InventoryMovement).
        order: Order the movement belongs to, so it can never be restocked twice.
    Returns:
        Updated target instance.
    Raises:
        InsufficientStockError: When adjustment would make stock negative.
    """
    variant = None
    if isinstance(target, Product):
        locked = Product.objects.select_for_update().get(pk=target.pk)
        label = f"product {locked.sku}"
    else:
        # Product first, then variant: saving a variant recalculates the product total.
        Product.objects.select_for_update().get(pk=target.product_id)
        locked = variant = ProductVariant.objects.select_for_update().get(pk=target.pk)
        label = f"variant {locked}"
    new_quantity = locked.stock_quantity + delta
    if new_quantity < 0:
        raise InsufficientStockError(f"Insufficient stock for {label}: {reason}")
    locked.stock_quantity = new_quantity
    locked.save(update_fields=["stock_quantity", "updated_at"])
    InventoryMovement.objects.create(
        product_id=variant.product_id if variant else locked.pk,
        variant=variant,
        order=order,
        delta=delta,
        balance_after=new_quantity,
        reason=reason[:160],
        actor=actor,
    )
    return locked


def has_delivered_purchase(*, product: Product, customer: CustomerProfile) -> bool:
    """Whether an order of this customer containing the product has been delivered."""
    from orders.models import OrderItem, OrderStatus

    return OrderItem.objects.filter(
        product=product, order__customer_profile=customer, order__order_status=OrderStatus.DELIVERED
    ).exists()


def review_refusal(*, product: Product, customer: CustomerProfile) -> str:
    """Why this customer may not review this product now, or "" when they may."""
    if not has_delivered_purchase(product=product, customer=customer):
        return "You can review a product once an order containing it has been delivered."
    if (
        Review.objects.filter(product=product, customer=customer)
        .exclude(moderation_status=ModerationStatus.REJECTED)
        .exists()
    ):
        return "You have already reviewed this product."
    return ""


@transaction.atomic
def submit_review(
    *,
    product: Product,
    customer: CustomerProfile,
    rating: int,
    title: str,
    body: str,
    is_verified_purchase: bool = False,
) -> Review:
    """
    Create a review in PENDING moderation state and notify admins via Celery.

    Params:
        product: Reviewed product.
        customer: Author customer profile.
        rating: Star rating 1–5.
        title: Review headline.
        body: Review body text.
        is_verified_purchase: Whether the customer bought this product.
    Returns:
        Created Review in PENDING status.
    """
    from catalog.tasks import notify_review_moderation
    from core.queueing import enqueue_after_commit

    review = Review.objects.create(
        product=product,
        customer=customer,
        rating=rating,
        title=title,
        body=body,
        is_verified_purchase=is_verified_purchase,
        moderation_status=ModerationStatus.PENDING,
    )
    enqueue_after_commit(notify_review_moderation, review_id=review.pk)
    return review


@transaction.atomic
def moderate_review(
    *,
    review_id: int,
    decision: str,
    moderator: User,
) -> Review:
    """
    Transition a review's moderation_status to APPROVED or REJECTED.

    Params:
        review_id: Primary key of the review.
        decision: ModerationStatus value (approved or rejected).
        moderator: Admin user performing moderation.
    Returns:
        Updated Review instance.
    """
    if decision not in (ModerationStatus.APPROVED, ModerationStatus.REJECTED):
        raise ValueError(f"Invalid moderation decision: {decision}")

    review = Review.objects.select_for_update().get(pk=review_id)
    review.moderation_status = decision
    review.moderated_by = moderator
    review.save(update_fields=["moderation_status", "moderated_by", "updated_at"])
    
    #dismiss the notification for all admins
    from notifications.models import Notification
    body_text = f'Review "{review.title}" on {review.product.name} awaits approval.'
    Notification.objects.filter(
        title="Review pending moderation", 
        body=body_text,
        is_read=False
    ).update(is_read=True)

    return review


def get_available_stock(*, target: Union[Product, ProductVariant]) -> int:
    """Calculates actual physical stock minus active unexpired reservations."""
    now = timezone.now()
    StockReservation.objects.filter(
        status=ReservationStatus.RESERVED,
        expires_at__lte=now,
    ).update(status=ReservationStatus.RELEASED, updated_at=now)

    if isinstance(target, Product):
        reserved = StockReservation.objects.filter(
            product=target,
            variant__isnull=True,
            status=ReservationStatus.RESERVED,
            expires_at__gt=now,
        ).aggregate(total=Sum("quantity"))["total"] or 0
        return max(0, target.stock_quantity - reserved)

    reserved = StockReservation.objects.filter(
        variant=target,
        status=ReservationStatus.RESERVED,
        expires_at__gt=now,
    ).aggregate(total=Sum("quantity"))["total"] or 0
    return max(0, target.stock_quantity - reserved)


@transaction.atomic
def reserve_inventory_for_order(*, order: Order, minutes: int = 15) -> bool:
    """Creates a 15-minute temporary reservation with row locks."""
    expires_at = timezone.now() + timedelta(minutes=minutes)

    StockReservation.objects.filter(order=order, status=ReservationStatus.RESERVED).update(
        status=ReservationStatus.RELEASED
    )

    # A fixed lock order keeps two multi-item checkouts from deadlocking.
    for item in order.items.order_by("product_id", "variant_id"):
        if item.variant:
            Product.objects.select_for_update().get(pk=item.product_id)
            locked = ProductVariant.objects.select_for_update().get(pk=item.variant.pk)
        else:
            locked = Product.objects.select_for_update().get(pk=item.product.pk)

        if get_available_stock(target=locked) < item.quantity:
            return False

    for item in order.items.all():
        StockReservation.objects.create(
            order=order,
            product=item.product,
            variant=item.variant,
            quantity=item.quantity,
            status=ReservationStatus.RESERVED,
            expires_at=expires_at,
        )
    return True


@transaction.atomic
def commit_inventory_reservations(*, order: Order) -> None:
    """Marks reservation as COMMITTED (orders.services handles the physical deduction)."""
    StockReservation.objects.select_for_update().filter(
        order=order, status=ReservationStatus.RESERVED
    ).update(status=ReservationStatus.COMMITTED, updated_at=timezone.now())


@transaction.atomic
def release_inventory_reservations(*, order: Order) -> None:
    """Releases reservation hold immediately."""
    StockReservation.objects.filter(
        order=order, status=ReservationStatus.RESERVED
    ).update(status=ReservationStatus.RELEASED, updated_at=timezone.now())


@transaction.atomic
def restock_order(order: Order, *, reason: str, quantities: dict[int, int] | None = None, actor=None) -> None:
    """
    Give back stock that this order actually took, and never more than that.

    ``quantities`` maps order item id to units (all items when omitted).
    """
    for item in order.items.select_related("product", "variant").order_by("product_id", "variant_id"):
        wanted = item.quantity if quantities is None else quantities.get(item.pk, 0)
        if wanted <= 0:
            continue
        Product.objects.select_for_update().get(pk=item.product_id)
        movements = InventoryMovement.objects.filter(order=order, product_id=item.product_id, variant=item.variant)
        if movements.exists():
            outstanding = -(movements.aggregate(total=Sum("delta"))["total"] or 0)
        else:
            # Orders placed before movements were recorded: trust the order quantity.
            outstanding = item.quantity
        units = min(wanted, outstanding)
        if units > 0:
            adjust_stock(target=item.variant or item.product, delta=units, reason=reason, order=order, actor=actor)
