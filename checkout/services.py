"""Write operations and business rules for the checkout app."""

from __future__ import annotations

from datetime import date
from typing import Any, Optional

from django.db import IntegrityError, transaction
from django.utils import timezone

from accounts.models import Address, CustomerProfile
from cart.models import Cart
from cart.selectors import CartSummary, get_cart_summary
from catalog.exceptions import InsufficientStockError
from catalog.services import (
    adjust_stock,
    get_available_stock,
    release_inventory_reservations,
    reserve_inventory_for_order,
)
from checkout.exceptions import CheckoutSessionError
from checkout.models import CheckoutSession, CheckoutSessionStatus
from compensation.services import capture
from core import meta_pixel
from core.exceptions import BusinessError
from core.money import apply_bps, from_paise, to_paise
from marketing.services import redeem_coupon_for_order
from members.models import Member, MemberStatus
from orders.models import Order, OrderItem, OrderStatus
from orders.services import generate_order_number, transition_order_status
from tokens import services as tokens

MIN_PAYABLE_PAISE = 100  # payment providers reject anything below one rupee


@transaction.atomic
def create_checkout_session(
    *,
    cart: Cart,
    customer_profile: Optional[CustomerProfile] = None,
    session_key: str = "",
) -> CheckoutSession:
    """Start or return the draft checkout session for a cart."""
    existing = CheckoutSession.objects.filter(cart=cart, status=CheckoutSessionStatus.DRAFT).first()
    if existing:
        return existing
    return CheckoutSession.objects.create(cart=cart, customer_profile=customer_profile, session_key=session_key)


@transaction.atomic
def update_checkout_session(
    *,
    checkout_session: CheckoutSession,
    address: Optional[Address] = None,
    delivery_date: Optional[date] = None,
    invoice_details: Optional[dict[str, Any]] = None,
) -> CheckoutSession:
    """Persist checkout step data on the session."""
    if address is not None:
        checkout_session.address = address
    if delivery_date is not None:
        checkout_session.delivery_date = delivery_date
    if invoice_details is not None:
        checkout_session.invoice_details = invoice_details
    checkout_session.save()
    return checkout_session


def token_quote(member: Member, summary: CartSummary) -> dict[str, int]:
    """How many tokens may be used on this cart, and what one is worth."""
    from compensation.models import ProductCompensation

    policy = tokens.get_policy()
    nothing = {"max_units": 0, "paise_per_token": policy.paise_per_token, "available": 0}
    if not policy.redemption_enabled or not policy.paise_per_token or member.status != MemberStatus.ACTIVE:
        return nothing
    eligible_ids = set(
        ProductCompensation.objects.filter(
            token_redeemable=True, product_id__in=[line.product.pk for line in summary.lines]
        ).values_list("product_id", flat=True)
    )
    subtotal = to_paise(summary.subtotal)
    eligible = sum(to_paise(line.line_subtotal) for line in summary.lines if line.product.pk in eligible_ids)
    if not subtotal or not eligible:
        return nothing
    eligible_net = eligible - to_paise(summary.coupon_discount) * eligible // subtotal
    cap = min(apply_bps(max(eligible_net, 0), policy.max_order_share_bps), to_paise(summary.grand_total) - MIN_PAYABLE_PAISE)
    available = tokens.ensure_account(member).available
    units = min(max(cap, 0) // policy.paise_per_token, available)
    if units < policy.min_redemption_units:
        units = 0
    return {"max_units": units, "paise_per_token": policy.paise_per_token, "available": available}


def _address_snapshot(session: CheckoutSession, contact: Optional[dict[str, str]]) -> dict[str, Any]:
    if session.address_id:
        addr = session.address
        profile = addr.customer_profile
        return {
            "name": profile.user.get_full_name() if profile and profile.user else "",
            "email": profile.user.email if profile and profile.user else "",
            "phone": profile.phone if profile else "",
            "label": addr.label,
            "line1": addr.line1,
            "line2": addr.line2,
            "city": addr.city,
            "state": addr.state or "",
            "pincode": addr.pincode or "",
        }
    return dict(contact or {})


def _order_item_variant_snapshot(*, product, variant) -> tuple[str, str]:
    """(variant_name, variant_sku) captured at purchase time so history survives later edits."""
    if variant is None:
        return "", ""
    sku = f"{product.sku}-{variant.sku_suffix}" if variant.sku_suffix else product.sku
    return variant.name, sku


def _create_items(order: Order, summary: CartSummary) -> None:
    for line in summary.lines:
        variant_name, variant_sku = _order_item_variant_snapshot(product=line.product, variant=line.variant)
        OrderItem.objects.create(
            order=order,
            product=line.product,
            variant=line.variant,
            variant_name=variant_name,
            variant_sku=variant_sku,
            quantity=line.quantity,
            unit_price=line.unit_price_at_add,
        )


def _apply_network_terms(order: Order, summary: CartSummary, *, buyer_user, referral_code: str, token_units: int) -> None:
    """Token discount, then the commission snapshot (calculated on what is actually paid)."""
    order.token_discount = 0
    order.total_amount = summary.grand_total
    if token_units:
        member = (
            Member.objects.filter(user=buyer_user).first()
            if buyer_user is not None and buyer_user.is_authenticated
            else None
        )
        if member is None:
            raise BusinessError("Sign in as a member to use tokens.", code="tokens_not_allowed")
        quote = token_quote(member, summary)
        if token_units < 0 or token_units > quote["max_units"]:
            raise BusinessError(
                f"You can use up to {quote['max_units']} tokens on this order.", code="tokens_not_allowed"
            )
        value = token_units * quote["paise_per_token"]
        order.token_discount = from_paise(value)
        order.total_amount = summary.grand_total - from_paise(value)
        order.save(update_fields=["token_discount", "total_amount", "updated_at"])
        tokens.reserve_for_order(member, order, token_units, value)
    else:
        order.save(update_fields=["token_discount", "total_amount", "updated_at"])
    capture.snapshot_order(order, attribution=capture.attribution_for(buyer_user, referral_code))


def _take_cod_stock(order: Order, reason: str) -> None:
    for item in order.items.order_by("product_id", "variant_id"):
        target = item.variant or item.product
        if get_available_stock(target=target) < item.quantity:
            name = f"{item.product.name} ({item.variant.name})" if item.variant else item.product.name
            raise InsufficientStockError(f"Item '{name}' is currently reserved or out of stock.")
        adjust_stock(target=target, delta=-item.quantity, reason=reason, order=order)


def _reserve_online_stock(order: Order) -> None:
    if not reserve_inventory_for_order(order=order, minutes=15):
        raise InsufficientStockError("One or more items in your cart just went out of stock.")


def _notify_new_order(order: Order) -> None:
    from notifications.tasks import dispatch_new_order_admin_notification

    transaction.on_commit(
        lambda: dispatch_new_order_admin_notification.delay(order_id=order.pk), robust=True
    )


def _sync_checkout_pending_order(
    *, order: Order, session: CheckoutSession, gateway_key: str, idempotency_key: str, **terms
) -> Order:
    """
    Bring an abandoned, unpaid order up to date with the cart and the chosen payment method.

    Any older provider payment for the previous total is rejected at confirmation time, because
    confirmation requires the paid amount to equal the order total.
    """
    summary = get_cart_summary(cart=session.cart)
    if not summary.lines:
        raise CheckoutSessionError("Cart is empty.")

    tokens.release_redemption(order)
    release_inventory_reservations(order=order)
    order.items.all().delete()
    _create_items(order, summary)

    order.subtotal = summary.subtotal
    order.coupon_discount = summary.coupon_discount
    order.delivery_charge = summary.delivery_charge
    order.idempotency_key = idempotency_key
    order.save(
        update_fields=["subtotal", "coupon_discount", "delivery_charge", "idempotency_key", "updated_at"]
    )
    _apply_network_terms(order, summary, **terms)

    if gateway_key == "cod":
        _take_cod_stock(order, f"order:{order.order_number}")
        transition_order_status(
            order=order,
            new_status=OrderStatus.PLACED_COD,
            note="Payment method switched to Cash on Delivery",
            send_notifications=False,
            force=True,
        )
        _notify_new_order(order)
    else:
        _reserve_online_stock(order)

    session.idempotency_key = idempotency_key
    session.save(update_fields=["idempotency_key", "updated_at"])
    return order


@transaction.atomic
def place_order(
    *,
    checkout_session_id: int,
    idempotency_key: str,
    gateway_key: str,
    customer_profile: Optional[CustomerProfile] = None,
    is_guest_checkout: bool = False,
    contact: Optional[dict[str, str]] = None,
    buyer_user=None,
    referral_code: str = "",
    token_units: int = 0,
) -> Order:
    """
    Atomically place an order from a checkout session.

    Idempotent: calling twice with the same ``idempotency_key`` returns the existing Order.
    Cash on delivery orders take stock now; online orders reserve it until payment.

    Raises:
        CheckoutSessionError: When the session cannot be placed.
        InsufficientStockError: When stock is insufficient (no oversell).
        BusinessError: When a coupon or token redemption is not allowed.
    """
    # "address" and "order" are nullable: PostgreSQL rejects FOR UPDATE across that join.
    session = (
        CheckoutSession.objects.select_for_update(of=("self",))
        .select_related("cart", "cart__currency")
        .filter(pk=checkout_session_id)
        .first()
    )
    if session is None:
        raise CheckoutSessionError("Checkout session not found.")
    if buyer_user is None and customer_profile is not None and not is_guest_checkout:
        buyer_user = customer_profile.user
    terms = {"buyer_user": buyer_user, "referral_code": referral_code, "token_units": token_units}

    if session.order_id:
        order = Order.objects.select_for_update().get(pk=session.order_id)
        # A session carries one order. Once it has moved on, repeats return it unchanged.
        if order.order_status != OrderStatus.CHECKOUT_PENDING or order.paid_at:
            return order
        return _sync_checkout_pending_order(
            order=order, session=session, gateway_key=gateway_key, idempotency_key=idempotency_key, **terms
        )

    existing = Order.objects.filter(idempotency_key=idempotency_key).first()
    if existing:
        if existing.cart_id != session.cart_id:
            raise CheckoutSessionError("This checkout request was already used. Please reload the page.")
        return existing
    if session.status != CheckoutSessionStatus.DRAFT:
        raise CheckoutSessionError("Checkout session is not in draft status.")

    # Delivery charge follows from the payment method; it is never taken from the browser.
    from core.services import get_site_settings

    session.cart.delivery_charge = get_site_settings().cod_delivery_charge if gateway_key == "cod" else 0
    session.cart.save(update_fields=["delivery_charge", "updated_at"])
    summary = get_cart_summary(cart=session.cart)
    if not summary.lines:
        raise CheckoutSessionError("Cart is empty.")

    snapshot = _address_snapshot(session, contact)
    invoice_details = dict(session.invoice_details or {})
    invoice_details["is_guest_checkout"] = is_guest_checkout
    is_cod = gateway_key == "cod"

    try:
        with transaction.atomic():
            order = Order.objects.create(
                customer_profile=customer_profile,
                cart=session.cart,
                order_number=generate_order_number(),
                idempotency_key=idempotency_key,
                order_status=OrderStatus.PLACED_COD if is_cod else OrderStatus.CHECKOUT_PENDING,
                # COD orders become sales at placement; other routes set this on transition.
                success_at=timezone.now() if is_cod else None,
                delivery_date=session.delivery_date,
                subtotal=summary.subtotal,
                coupon_discount=summary.coupon_discount,
                delivery_charge=summary.delivery_charge,
                total_amount=summary.grand_total,
                currency=session.cart.currency,
                delivery_address_snapshot=snapshot,
                invoice_details=invoice_details,
            )
    except IntegrityError as exc:
        duplicate = Order.objects.filter(idempotency_key=idempotency_key, cart=session.cart).first()
        if duplicate:
            return duplicate
        raise CheckoutSessionError("The order could not be created. Please try again.") from exc

    _create_items(order, summary)
    if summary.coupon_code and summary.coupon_discount:
        redeem_coupon_for_order(
            code=summary.coupon_code,
            order=order,
            customer_profile=customer_profile,
            email=snapshot.get("email", ""),
        )
    _apply_network_terms(order, summary, **terms)

    session.order = order
    session.idempotency_key = idempotency_key
    session.customer_profile = customer_profile
    session.save(update_fields=["order", "idempotency_key", "customer_profile", "updated_at"])

    if is_cod:
        _take_cod_stock(order, f"order:{order.order_number}")
        _notify_new_order(order)
        meta_pixel.dispatch_purchase_event(order)
    else:
        _reserve_online_stock(order)
    return order
