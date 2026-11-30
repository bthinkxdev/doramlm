"""
Payment state changes.

Money is recorded as received only from a server-side confirmation: a signature-verified
webhook, a provider API lookup, or an administrator's record of cash collected on delivery.
"""

from __future__ import annotations

import logging
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any

from django.db import transaction
from django.utils import timezone

from audit import services as audit
from core.exceptions import BusinessError
from core.money import to_paise
from events.services import publish
from payments import razorpay
from payments.models import (
    PaymentStatus,
    PaymentTransaction,
    RazorpayWebhookEvent,
    RazorpayWebhookEventStatus,
)
from payments.registry import get_payment_adapter

if TYPE_CHECKING:
    from orders.models import Order

logger = logging.getLogger(__name__)

DUPLICATE_PAYMENT = "duplicate payment"


def complete_checkout(order) -> None:
    """The customer has committed to the order: close the session and empty the cart."""
    from cart.models import CartItem
    from checkout.models import CheckoutSession, CheckoutSessionStatus

    for session in CheckoutSession.objects.filter(order=order):
        session.status = CheckoutSessionStatus.COMPLETED
        session.save(update_fields=["status", "updated_at"])
    if order.cart:
        CartItem.objects.filter(cart=order.cart).delete()


def _publish_paid(order) -> None:
    publish("order.paid", {"order_id": order.pk}, dedupe_key=f"paid:{order.pk}")


@transaction.atomic
def confirm_payment_success(
    *,
    payment_transaction: PaymentTransaction,
    external_transaction_id: str = "",
) -> PaymentTransaction:
    """
    The single point where online money is recorded.

    Idempotent and concurrency safe: callers serialise on the transaction row and later ones
    see ``SUCCESS`` and return. Money that cannot be matched to the order as it stands
    (second payment, changed total, cancelled order, lost token reservation) is recorded and
    flagged for refund; it never fulfils the order or earns commission.
    """
    from orders.models import Order, OrderStatus, PaymentState
    from orders.services import transition_order_status
    from tokens import services as tokens

    tx = PaymentTransaction.objects.select_for_update().get(pk=payment_transaction.pk)
    if tx.status in (PaymentStatus.SUCCESS, PaymentStatus.REFUNDED):
        return tx
    order = Order.objects.select_for_update().get(pk=tx.order_id)

    tx.status = PaymentStatus.SUCCESS
    if external_transaction_id:
        tx.external_transaction_id = external_transaction_id
    tx.save(update_fields=["status", "external_transaction_id", "updated_at"])

    problem = ""
    if order.payment_transactions.filter(status=PaymentStatus.SUCCESS).exclude(pk=tx.pk).exists():
        problem = DUPLICATE_PAYMENT
    elif tx.amount != order.total_amount:
        problem = "amount differs from the order total"
    elif order.order_status in (OrderStatus.CANCELLED, OrderStatus.REFUNDED):
        problem = "order was already closed"
    if not problem:
        try:
            with transaction.atomic():
                tokens.commit_redemption(order)
        except BusinessError:
            problem = "token reservation was released before payment"

    if problem:
        tx.metadata = {**(tx.metadata or {}), "needs_refund": problem}
        tx.save(update_fields=["metadata", "updated_at"])
        audit.record(action="payment.needs_refund", entity=tx, reason=problem)
        logger.error("Payment %s needs a refund: %s", tx.pk, problem)
        if problem != DUPLICATE_PAYMENT:
            order.payment_state = PaymentState.CAPTURED
            order.save(update_fields=["payment_state", "updated_at"])
            if order.order_status == OrderStatus.CHECKOUT_PENDING:
                transition_order_status(
                    order=order,
                    new_status=OrderStatus.PAID_UNFULFILLED,
                    note=f"Payment received but {problem}. Review and refund.",
                    force=True,
                )
        return tx

    order.payment_state = PaymentState.CAPTURED
    order.paid_at = timezone.now()
    order.save(update_fields=["payment_state", "paid_at", "updated_at"])
    complete_checkout(order)
    _publish_paid(order)

    if tx.gateway_key != "cod" and order.order_status in (
        OrderStatus.CHECKOUT_PENDING,
        OrderStatus.PAID_UNFULFILLED,
    ):
        from catalog.exceptions import InsufficientStockError
        from catalog.services import commit_inventory_reservations

        try:
            with transaction.atomic():
                commit_inventory_reservations(order=order)
                transition_order_status(
                    order=order,
                    new_status=OrderStatus.CONFIRMED,
                    note="Payment successful",
                    force=True,
                )
            from notifications.tasks import dispatch_order_confirmation_notification

            transaction.on_commit(
                lambda: dispatch_order_confirmation_notification.delay(order_id=order.pk), robust=True
            )
        except InsufficientStockError as exc:
            logger.error("Late payment for out-of-stock order %s: %s", order.order_number, exc)
            order.refresh_from_db()
            transition_order_status(
                order=order,
                new_status=OrderStatus.PAID_UNFULFILLED,
                note=f"Payment captured ({external_transaction_id}) but stock unavailable. Restock or refund.",
                force=True,
            )
    return tx


@transaction.atomic
def confirm_payment_failed(*, payment_transaction: PaymentTransaction) -> PaymentTransaction:
    """Mark an attempt failed. Never downgrades money already received."""
    from catalog.services import release_inventory_reservations
    from orders.models import Order, PaymentState

    tx = PaymentTransaction.objects.select_for_update().get(pk=payment_transaction.pk)
    if tx.status not in (PaymentStatus.PENDING, PaymentStatus.AUTHORIZED):
        return tx
    tx.status = PaymentStatus.FAILED
    tx.save(update_fields=["status", "updated_at"])

    order = Order.objects.select_for_update().get(pk=tx.order_id)
    live = order.payment_transactions.filter(
        status__in=[PaymentStatus.PENDING, PaymentStatus.AUTHORIZED, PaymentStatus.SUCCESS]
    )
    if not live.exists():
        release_inventory_reservations(order=order)
        if order.payment_state in (PaymentState.UNPAID, PaymentState.AUTHORIZED):
            order.payment_state = PaymentState.FAILED
            order.save(update_fields=["payment_state", "updated_at"])
    return tx


def process_payment(*, order: Order, gateway_key: str, payment_data: dict[str, Any]) -> PaymentTransaction:
    """
    Start a payment attempt. The provider is called outside any database transaction so no row
    stays locked while waiting on the network.
    """
    adapter = get_payment_adapter(gateway_key=gateway_key)
    metadata = {"order_id": order.pk, "order_number": order.order_number, **payment_data}

    with transaction.atomic():
        PaymentTransaction.objects.filter(order=order, status=PaymentStatus.PENDING).update(
            status=PaymentStatus.FAILED
        )
        payment_tx = PaymentTransaction.objects.create(
            order=order,
            gateway_key=gateway_key,
            amount=order.total_amount,
            currency=order.currency,
            status=PaymentStatus.PENDING,
            metadata=metadata,
        )

    try:
        intent = adapter.create_payment_intent(
            amount=order.total_amount, currency=order.currency.code, metadata=metadata
        )
    except BusinessError:
        confirm_payment_failed(payment_transaction=payment_tx)
        raise

    with transaction.atomic():
        payment_tx.external_intent_id = intent.intent_id
        payment_tx.metadata = {**metadata, **intent.metadata}
        payment_tx.save(update_fields=["external_intent_id", "metadata", "updated_at"])
        if not adapter.is_async:
            complete_checkout(order)  # cash on delivery: committed, but not yet paid
    return payment_tx


@transaction.atomic
def record_cod_collection(order, *, reference: str, actor, request=None) -> PaymentTransaction:
    """An administrator confirms the courier's cash reached the business."""
    from orders.models import Order, OrderStatus, PaymentState
    from tokens import services as tokens

    order = Order.objects.select_for_update().get(pk=order.pk)
    reference = reference.strip()
    if order.order_status != OrderStatus.DELIVERED:
        raise BusinessError("Record cash only after the order is delivered.")
    if len(reference) < 4:
        raise BusinessError("Enter the courier remittance or receipt reference.", code="reference_required")
    if order.paid_at:
        raise BusinessError("This order is already marked paid.", code="already_paid")
    tx = (
        PaymentTransaction.objects.select_for_update()
        .filter(order=order, gateway_key="cod")
        .exclude(status__in=[PaymentStatus.SUCCESS, PaymentStatus.REFUNDED])
        .order_by("-id")
        .first()
    )
    if tx is None:
        raise BusinessError("This order has no cash on delivery payment to collect.")
    tx.status = PaymentStatus.SUCCESS
    tx.external_transaction_id = f"cod:{order.pk}:{reference}"[:120]
    tx.save(update_fields=["status", "external_transaction_id", "updated_at"])
    tokens.commit_redemption(order)
    order.payment_state = PaymentState.CAPTURED
    order.paid_at = timezone.now()
    order.save(update_fields=["payment_state", "paid_at", "updated_at"])
    _publish_paid(order)
    audit.record(
        action="payment.cod_collected",
        actor=actor,
        entity=tx,
        after={"reference": reference, "amount": str(tx.amount)},
        request=request,
    )
    return tx


# --- online confirmation ---------------------------------------------------------------------
def _apply_provider_payment(tx: PaymentTransaction, payment: dict[str, Any]) -> str:
    """Act on a payment object fetched from Razorpay. Returns paid, failed, pending or invalid."""
    expected = to_paise(tx.amount)
    if (
        payment.get("order_id") != tx.external_intent_id
        or payment.get("amount") != expected
        or str(payment.get("currency", "")).upper() != tx.currency.code.upper()
    ):
        logger.error("Provider payment does not match transaction %s", tx.pk)
        return "invalid"
    status = payment.get("status")
    if status == "authorized":
        try:
            payment = razorpay.capture(payment["id"], amount_paise=expected, currency=tx.currency.code)
        except razorpay.GatewayError:
            # With auto-capture on, "already captured" is also an error: ask again.
            payment = razorpay.fetch_payment(payment["id"])
        status = payment.get("status")
    if status == "captured":
        confirm_payment_success(payment_transaction=tx, external_transaction_id=payment["id"])
        return "paid"
    if status == "failed":
        confirm_payment_failed(payment_transaction=tx)
        return "failed"
    return "pending"


def verify_checkout_return(*, razorpay_order_id: str, payment_id: str, signature: str):
    """
    Handle the browser's return from Razorpay. The order is found only through the signed
    Razorpay order id; nothing else the browser sends is trusted.

    Returns ``(transaction or None, outcome)``. An invalid signature changes nothing.
    """
    if not razorpay.verify_checkout_signature(
        order_id=razorpay_order_id, payment_id=payment_id, signature=signature
    ):
        return None, "invalid"
    tx = (
        PaymentTransaction.objects.select_related("currency", "order")
        .filter(external_intent_id=razorpay_order_id, gateway_key__startswith="razorpay")
        .order_by("-id")
        .first()
    )
    if tx is None:
        return None, "invalid"
    if tx.status == PaymentStatus.SUCCESS:
        return tx, "paid"
    try:
        outcome = _apply_provider_payment(tx, razorpay.fetch_payment(payment_id))
    except razorpay.GatewayError:
        outcome = "pending"  # the webhook or reconciliation will settle it
    return tx, outcome


def reconcile_pending_payments(*, older_than_minutes: int = 5, newer_than_days: int = 7) -> int:
    """Ask Razorpay about attempts we never heard back on. Returns how many were settled."""
    if not razorpay.is_configured():
        return 0
    now = timezone.now()
    pending = PaymentTransaction.objects.select_related("currency").filter(
        gateway_key__startswith="razorpay",
        status__in=[PaymentStatus.PENDING, PaymentStatus.AUTHORIZED, PaymentStatus.FAILED],
        external_intent_id__startswith="order_",
        created_at__lte=now - timedelta(minutes=older_than_minutes),
        created_at__gte=now - timedelta(days=newer_than_days),
    )
    settled = 0
    for tx in pending.iterator():
        try:
            for payment in razorpay.fetch_order_payments(tx.external_intent_id):
                if payment.get("status") in ("captured", "authorized"):
                    if _apply_provider_payment(tx, payment) == "paid":
                        settled += 1
                        break
        except razorpay.GatewayError:
            logger.warning("Reconciliation could not check transaction %s", tx.pk, exc_info=True)
    return settled


# --- webhooks --------------------------------------------------------------------------------
def verify_razorpay_webhook_signature(*, payload: bytes, signature: str) -> bool:
    return razorpay.verify_webhook_signature(payload=payload, signature=signature)


_PAYMENT_EVENTS = frozenset({"payment.captured", "order.paid", "payment.failed", "payment.authorized"})
_REFUND_EVENTS = frozenset({"refund.processed", "refund.failed"})


def _finish(event, status, tx=None):
    event.status = status
    event.payment_transaction = tx
    event.save(update_fields=["status", "payment_transaction", "updated_at"])
    return event, True


@transaction.atomic
def handle_razorpay_webhook_event(
    *, event_id: str, event_type: str, event_data: dict[str, Any]
) -> tuple[RazorpayWebhookEvent, bool]:
    """
    Idempotent entry point for signature-verified webhooks.

    The event row and its effects commit together: if processing crashes, neither is stored and
    Razorpay's redelivery is processed normally. ``event_id`` deduplicates redeliveries; the
    transaction status guard covers two different events about one payment.

    Returns ``(event, created)``; ``created`` False means a duplicate with no side effects.
    """
    payload = event_data.get("payload") or {}
    entity = (payload.get("payment") or {}).get("entity") or {}
    refund_entity = (payload.get("refund") or {}).get("entity") or {}

    razorpay_order_id = str(entity.get("order_id") or "")
    payment_id = str(entity.get("id") or "")
    amount_paise = entity.get("amount")
    currency_code = str(entity.get("currency") or "")
    entity_status = str(entity.get("status") or "")

    event, created = RazorpayWebhookEvent.objects.get_or_create(
        event_id=event_id,
        defaults={
            "event_type": event_type,
            "razorpay_order_id": razorpay_order_id,
            "razorpay_payment_id": payment_id or str(refund_entity.get("payment_id") or ""),
            "payload": event_data,
            "status": RazorpayWebhookEventStatus.ERROR,
        },
    )
    if not created:
        logger.info("Ignoring duplicate Razorpay webhook: event_id=%s", event_id)
        return event, False

    if event_type in _REFUND_EVENTS:
        from payments import refunds

        handled = refunds.apply_provider_event(event_type, refund_entity)
        return _finish(
            event,
            RazorpayWebhookEventStatus.PROCESSED if handled else RazorpayWebhookEventStatus.UNKNOWN_TRANSACTION,
        )
    if event_type not in _PAYMENT_EVENTS:
        return _finish(event, RazorpayWebhookEventStatus.IGNORED_EVENT_TYPE)

    if event_type == "payment.failed":
        complete = razorpay_order_id and amount_paise is not None
    else:
        complete = razorpay_order_id and payment_id and amount_paise is not None and currency_code and entity_status
    if not complete:
        logger.error("Incomplete Razorpay webhook: event_id=%s type=%s", event_id, event_type)
        return event, True
    try:
        received = int(amount_paise)
    except (TypeError, ValueError):
        logger.error("Non-numeric amount in Razorpay webhook: event_id=%s", event_id)
        return event, True

    tx = (
        PaymentTransaction.objects.filter(external_intent_id=razorpay_order_id, gateway_key__startswith="razorpay")
        .select_related("currency", "order")
        .order_by("-id")
        .first()
    )
    if tx is None:
        logger.warning("Unknown Razorpay transaction: event_id=%s order=%s", event_id, razorpay_order_id)
        return _finish(event, RazorpayWebhookEventStatus.UNKNOWN_TRANSACTION)
    try:
        expected = to_paise(Decimal(tx.amount))
    except (InvalidOperation, ValueError):
        expected = None
    if expected is None or received != expected:
        logger.error("Webhook amount mismatch: event_id=%s tx=%s %s != %s", event_id, tx.pk, received, expected)
        return _finish(event, RazorpayWebhookEventStatus.AMOUNT_MISMATCH, tx)
    if currency_code and currency_code.upper() != (tx.currency.code or "").upper():
        logger.error("Webhook currency mismatch: event_id=%s tx=%s", event_id, tx.pk)
        return _finish(event, RazorpayWebhookEventStatus.CURRENCY_MISMATCH, tx)

    if event_type == "payment.failed":
        confirm_payment_failed(payment_transaction=tx)
    elif event_type == "payment.authorized":
        if tx.status == PaymentStatus.PENDING:
            tx.status = PaymentStatus.AUTHORIZED
            tx.save(update_fields=["status", "updated_at"])
    else:
        if entity_status != "captured":
            logger.error("Webhook status not captured: event_id=%s status=%s", event_id, entity_status)
            return _finish(event, RazorpayWebhookEventStatus.ERROR, tx)
        if tx.external_transaction_id and tx.external_transaction_id != payment_id:
            logger.error("Webhook payment id mismatch: event_id=%s tx=%s", event_id, tx.pk)
            return _finish(event, RazorpayWebhookEventStatus.PAYMENT_ID_MISMATCH, tx)
        confirm_payment_success(payment_transaction=tx, external_transaction_id=payment_id)
    return _finish(event, RazorpayWebhookEventStatus.PROCESSED, tx)
