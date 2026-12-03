"""
Refunds: requested, initiated with the provider, then processed.

Only a processed refund changes order money, restocks and returns tokens. Earnings are final and are never reversed.
"""

from __future__ import annotations

import logging
import secrets

from django.db import transaction
from django.db.models import Sum
from django.db.models.functions import Coalesce
from django.utils import timezone

from audit import services as audit
from core.exceptions import BusinessError
from core.money import format_inr, prorate, to_paise
from events.services import publish
from payments import razorpay
from payments.models import (
    PaymentStatus,
    PaymentTransaction,
    Refund,
    RefundLine,
    RefundMethod,
    RefundStatus,
)

logger = logging.getLogger(__name__)
_MONEY_IN = (PaymentStatus.SUCCESS, PaymentStatus.REFUNDED)


def captured_paise(order) -> int:
    return sum(to_paise(tx.amount) for tx in order.payment_transactions.filter(status__in=_MONEY_IN))


def committed_paise(queryset) -> int:
    """Refunded or in flight: everything except failed refunds."""
    return queryset.exclude(status=RefundStatus.FAILED).aggregate(total=Coalesce(Sum("amount_paise"), 0))["total"]


def refundable_paise(order) -> int:
    return captured_paise(order) - committed_paise(order.refunds.all())


def _check_lines(order, lines: dict[int, int]) -> list[tuple]:
    items = {item.pk: item for item in order.items.all()}
    checked = []
    for item_id, quantity in lines.items():
        item = items.get(item_id)
        if item is None or quantity <= 0:
            raise BusinessError("Choose items from this order.")
        taken = RefundLine.objects.filter(order_item=item).exclude(refund__status=RefundStatus.FAILED).aggregate(
            total=Coalesce(Sum("quantity"), 0)
        )["total"]
        if quantity > item.quantity - taken:
            raise BusinessError("More units than remain refundable were selected.")
        checked.append((item, quantity))
    return checked


@transaction.atomic
def request_refund(
    order,
    *,
    amount_paise: int,
    reason: str,
    key: str,
    method: str,
    actor=None,
    manual_reference: str = "",
    lines: dict[int, int] | None = None,
    restock: bool = False,
    transaction_id: int | None = None,
    request=None,
) -> Refund:
    from orders.models import Order

    order = Order.objects.select_for_update().get(pk=order.pk)
    existing = Refund.objects.filter(idempotency_key=key).first()
    if existing:
        if existing.order_id != order.pk or existing.amount_paise != amount_paise:
            raise BusinessError("This refund reference was used for different values.", code="key_reused")
        return existing
    if len(reason.strip()) < 3:
        raise BusinessError("Give a reason for the refund.", code="reason_required")
    if not isinstance(amount_paise, int) or amount_paise <= 0:
        raise BusinessError("Enter a refund amount greater than zero.", code="invalid_amount")
    available = refundable_paise(order)
    if amount_paise > available:
        raise BusinessError(f"Only {format_inr(max(available, 0))} can still be refunded.", code="exceeds_captured")

    candidates = order.payment_transactions.select_for_update().filter(status=PaymentStatus.SUCCESS).order_by("-id")
    if transaction_id:
        candidates = candidates.filter(pk=transaction_id)
    payment = next(
        (tx for tx in candidates if to_paise(tx.amount) - committed_paise(tx.refunds.all()) >= amount_paise), None
    )
    if payment is None:
        raise BusinessError("No single payment can cover that amount.", code="exceeds_captured")
    if method == RefundMethod.RAZORPAY:
        if not payment.gateway_key.startswith("razorpay") or not payment.external_transaction_id:
            raise BusinessError("That payment was not made through Razorpay. Record a manual refund.")
    elif method == RefundMethod.MANUAL:
        if len(manual_reference.strip()) < 4:
            raise BusinessError("Enter the bank, UPI or receipt reference of the refund.", code="reference_required")
    else:
        raise BusinessError("Unknown refund method.")
    checked = _check_lines(order, lines) if lines else []

    refund = Refund.objects.create(
        order=order,
        payment_transaction=payment,
        reference=f"RF{timezone.localdate():%y%m%d}{secrets.token_hex(5).upper()}",
        idempotency_key=key,
        amount_paise=amount_paise,
        method=method,
        manual_reference=manual_reference.strip()[:80],
        reason=reason.strip()[:300],
        restock=restock,
        affects_order=(payment.metadata or {}).get("needs_refund") != "duplicate payment",
        created_by=actor,
    )
    RefundLine.objects.bulk_create(
        [RefundLine(refund=refund, order_item=item, quantity=quantity) for item, quantity in checked]
    )
    audit.record(
        action="refund.requested",
        actor=actor,
        entity=refund,
        after={"order": order.order_number, "amount_paise": amount_paise, "method": method},
        reason=reason,
        request=request,
    )
    if method == RefundMethod.MANUAL:
        return mark_processed(refund.pk)
    transaction.on_commit(lambda: submit_to_provider(refund.pk), robust=True)
    return refund


def submit_to_provider(refund_id: int) -> Refund:
    """
    Send a requested refund to Razorpay. Safe to retry: an earlier submission with the same
    reference is adopted instead of refunding twice.
    """
    with transaction.atomic():
        # Holding the row lock stops two operators submitting the same refund at once.
        refund = Refund.objects.select_for_update(of=("self",)).select_related("payment_transaction").get(pk=refund_id)
        if refund.method != RefundMethod.RAZORPAY or refund.status != RefundStatus.REQUESTED:
            return refund
        payment_id = refund.payment_transaction.external_transaction_id
        try:
            result = next(
                (
                    item
                    for item in razorpay.fetch_refunds(payment_id)
                    if item.get("receipt") == refund.reference
                    or (item.get("notes") or {}).get("reference") == refund.reference
                ),
                None,
            ) or razorpay.create_refund(payment_id, amount_paise=refund.amount_paise, receipt=refund.reference)
        except razorpay.GatewayError as exc:
            refund.last_error = exc.message[:300]
            refund.save(update_fields=["last_error", "updated_at"])
            return refund
        refund.provider_refund_id = result["id"]
        refund.status = RefundStatus.INITIATED
        refund.last_error = ""
        refund.save(update_fields=["provider_refund_id", "status", "last_error", "updated_at"])
    if result.get("status") == "processed":
        return mark_processed(refund.pk)
    return refund


@transaction.atomic
def mark_processed(refund_id: int) -> Refund:
    """Apply a completed refund exactly once."""
    from catalog.services import restock_order
    from orders.models import Order, OrderStatus, PaymentState
    from orders.services import transition_order_status
    from tokens import services as tokens

    order_id = Refund.objects.values_list("order_id", flat=True).get(pk=refund_id)
    order = Order.objects.select_for_update().get(pk=order_id)
    refund = Refund.objects.select_for_update().get(pk=refund_id)
    if refund.status == RefundStatus.PROCESSED:
        return refund
    refund.status = RefundStatus.PROCESSED
    refund.processed_at = timezone.now()
    refund.save(update_fields=["status", "processed_at", "updated_at"])

    payment = PaymentTransaction.objects.select_for_update().get(pk=refund.payment_transaction_id)
    done = payment.refunds.filter(status=RefundStatus.PROCESSED).aggregate(total=Sum("amount_paise"))["total"]
    if done >= to_paise(payment.amount):
        payment.status = PaymentStatus.REFUNDED
        payment.save(update_fields=["status", "updated_at"])

    if refund.affects_order:
        processed = order.refunds.filter(status=RefundStatus.PROCESSED, affects_order=True).aggregate(
            total=Sum("amount_paise")
        )["total"]
        paid = to_paise(order.total_amount)
        fully = processed >= min(paid, captured_paise(order))
        order.payment_state = PaymentState.REFUNDED if fully else PaymentState.PARTIALLY_REFUNDED
        order.save(update_fields=["payment_state", "updated_at"])
        if refund.restock and order.order_status != OrderStatus.CANCELLED:
            quantities = {line.order_item_id: line.quantity for line in refund.lines.all()} or None
            if quantities or fully:
                restock_order(order, reason=f"refund:{refund.reference}", quantities=quantities)
        if fully and order.order_status != OrderStatus.REFUNDED:
            transition_order_status(
                order=order,
                new_status=OrderStatus.REFUNDED,
                note=f"Refund {refund.reference}",
                force=True,
                restock=False,
            )
        redemption = getattr(order, "token_redemption", None)
        if redemption is not None:
            target = redemption.units if fully else prorate(redemption.units, processed, paid)
            tokens.refund_redemption(order, target, key=f"refund:{refund.pk}:tokens")
        publish(
            "order.refunded",
            {"order_id": order.pk, "refund_id": refund.pk},
            dedupe_key=f"refund:{refund.pk}",
        )
    audit.record(action="refund.processed", entity=refund, after={"amount_paise": refund.amount_paise})
    return refund


@transaction.atomic
def mark_failed(refund_id: int, *, error: str) -> Refund:
    refund = Refund.objects.select_for_update().get(pk=refund_id)
    if refund.status in (RefundStatus.PROCESSED, RefundStatus.FAILED):
        return refund
    refund.status = RefundStatus.FAILED
    refund.last_error = error[:300]
    refund.save(update_fields=["status", "last_error", "updated_at"])
    audit.record(action="refund.failed", entity=refund, reason=error)
    return refund


def apply_provider_event(event_type: str, entity: dict) -> bool:
    """Handle refund webhooks. Returns False for refunds this platform does not know."""
    provider_id = str(entity.get("id") or "")
    reference = str(entity.get("receipt") or (entity.get("notes") or {}).get("reference") or "")
    refund = Refund.objects.filter(provider_refund_id=provider_id).first() if provider_id else None
    if refund is None and reference:
        refund = Refund.objects.filter(reference=reference, method=RefundMethod.RAZORPAY).first()
        if refund and not refund.provider_refund_id and provider_id:
            refund.provider_refund_id = provider_id
            refund.save(update_fields=["provider_refund_id", "updated_at"])
    if refund is None or entity.get("amount") != refund.amount_paise:
        logger.error("Unmatched refund webhook: %s %s", event_type, provider_id)
        return False
    if event_type == "refund.processed":
        mark_processed(refund.pk)
    else:
        mark_failed(refund.pk, error="Razorpay reported the refund as failed.")
    return True
