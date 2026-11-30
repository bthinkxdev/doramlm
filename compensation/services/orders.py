"""Turn paid and refunded orders into volume, commissions and their reversals."""

from __future__ import annotations

from django.db import transaction
from django.db.models import Sum
from django.db.models.functions import Coalesce

from compensation.models import (
    Commission,
    CommissionKind,
    CommissionRun,
    OrderAttribution,
    OrderLineCompensation,
    PersonalVolumeEntry,
)
from compensation.selectors import active_version, personal_volume
from compensation.services import binary, referral
from compensation.services.earnings import reverse_to
from core.money import prorate, to_paise
from events.services import publish
from members import services as members
from orders.models import Order, OrderStatus


def _lines(order: Order):
    return list(
        OrderLineCompensation.objects.filter(order_item__order=order).select_related("order_item__product")
    )


@transaction.atomic
def process_paid_order(order_id: int) -> CommissionRun | None:
    """
    Calculate everything a paid order earns, once.

    The version active now is recorded on the run. If none is active the order earns nothing and
    is never recalculated by a later plan.
    """
    order = Order.objects.select_for_update().get(pk=order_id)
    if order.paid_at is None:
        return None
    existing = CommissionRun.objects.filter(order=order).first()
    if existing:
        return existing

    attribution = OrderAttribution.objects.filter(order=order).select_related("member").first()
    lines = _lines(order)
    version = active_version()
    run = CommissionRun(
        order=order,
        version=version,
        commissionable_paise=sum(line.commissionable_paise for line in lines),
        bv_paise=sum(line.bv_paise for line in lines),
        pv=sum(line.pv for line in lines),
    )
    if attribution is None:
        run.note = "No member is attributed to this order."
    elif version is None:
        run.note = "No compensation plan was active when the order was paid."
    run.save()

    if attribution is None:
        return run

    member = attribution.member
    if run.pv:
        PersonalVolumeEntry.objects.create(member=member, order=order, pv=run.pv, idempotency_key=f"pv:{order.pk}")
    if version is None:
        return run

    if version.activation_min_pv and not member.activated_at:
        if personal_volume(member) >= version.activation_min_pv:
            members.activate(member, reason=f"Reached {version.activation_min_pv} personal volume")
            member.refresh_from_db()
    if version.referral_enabled:
        referral.pay_referral(run, attribution, lines)
        run.save(update_fields=["skipped"])
    if version.binary_enabled:
        binary.credit_volume(order, member, sum(line.bv_paise for line in lines if line.binary_eligible))
    if run.pv:
        publish("member.eligibility_changed", {"member_id": member.pk}, dedupe_key=f"pv:{order.pk}")
    return run


def _refunded_share(order: Order, lines, attribute: str, total: int) -> int:
    """
    Cumulative part of ``attribute`` that processed refunds have taken back.

    Item-level refunds use exactly those lines; amount-only refunds apply proportionally.
    """
    from payments.models import RefundStatus

    if order.order_status == OrderStatus.CANCELLED:
        return total
    refunds = order.refunds.filter(status=RefundStatus.PROCESSED, affects_order=True).prefetch_related("lines")
    paid = to_paise(order.total_amount)
    if sum(refund.amount_paise for refund in refunds) >= paid:
        return total
    by_item = {line.order_item_id: line for line in lines}
    share = 0
    for refund in refunds:
        refund_lines = list(refund.lines.all())
        if refund_lines:
            for refund_line in refund_lines:
                line = by_item.get(refund_line.order_item_id)
                if line:
                    share += prorate(getattr(line, attribute), refund_line.quantity, line.quantity)
        else:
            share += prorate(total, refund.amount_paise, paid)
    return min(share, total)


@transaction.atomic
def process_reversal(order_id: int, reference: str) -> None:
    """
    Compensating entries after a processed refund or the cancellation of a paid order.

    ``reference`` identifies the cause, so repeating it changes nothing.
    """
    order = Order.objects.select_for_update().get(pk=order_id)
    run = process_paid_order(order_id)  # the reversal can be handled before the sale was
    if run is None or not OrderAttribution.objects.filter(order=order).exists():
        return
    lines = _lines(order)

    refunded_base = _refunded_share(order, lines, "commissionable_paise", run.commissionable_paise)
    for commission in Commission.objects.filter(order=order, kind=CommissionKind.REFERRAL).order_by("beneficiary_id"):
        reverse_to(
            commission.pk,
            prorate(commission.amount_paise, refunded_base, run.commissionable_paise),
            reference=reference,
            description=f"Refund on order {order.order_number}",
        )

    binary_total = sum(line.bv_paise for line in lines if line.binary_eligible)
    refunded_bv = _refunded_share(order, lines, "bv_paise", binary_total)
    binary.reverse_order_volume(order, refunded_bv, binary_total, reference=reference)

    attribution = order.attribution
    original = PersonalVolumeEntry.objects.filter(idempotency_key=f"pv:{order.pk}").first()
    if original:
        already = -PersonalVolumeEntry.objects.filter(order=order, pv__lt=0).aggregate(
            total=Coalesce(Sum("pv"), 0)
        )["total"]
        delta = _refunded_share(order, lines, "pv", original.pv) - already
        if delta > 0:
            PersonalVolumeEntry.objects.get_or_create(
                idempotency_key=f"pv:{order.pk}:{reference}",
                defaults={"member": attribution.member, "order": order, "pv": -delta},
            )
            publish(
                "member.eligibility_changed",
                {"member_id": attribution.member_id},
                dedupe_key=f"pv:{order.pk}:{reference}",
            )
