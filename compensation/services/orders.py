"""Turn paid orders into activation, volume and commissions. Income is final: nothing is taken back."""

from __future__ import annotations

from django.db import transaction
from django.db.models import Q

from compensation.models import (
    AttributionKind,
    CommissionRun,
    OrderAttribution,
    OrderLineCompensation,
    PersonalVolumeEntry,
    PurchaseActivation,
)
from compensation.selectors import active_version, paid_orders, personal_volume
from compensation.services import binary, joining, pairs, referral
from core.money import format_inr, to_paise
from core.services import get_site_settings
from events.services import publish
from members import services as members
from members.models import Member, MemberStatus
from orders.models import Order

PURCHASE = "purchase"
POINTS = "points"


def _lines(order: Order):
    return list(
        OrderLineCompensation.objects.filter(order_item__order=order).select_related("order_item__product")
    )


def is_repurchase(order: Order, member: Member) -> bool:
    """
    True from the member's second purchase onwards.

    It is the order of purchases that counts, not activation: a first order below the activation
    minimum is still a first purchase, and the order after it is a repurchase. Orders since
    cancelled or fully refunded do not count as an earlier purchase.
    """
    if order.paid_at is None:
        return False
    earlier = Q(paid_at__lt=order.paid_at) | Q(paid_at=order.paid_at, pk__lt=order.pk)
    return paid_orders(member).exclude(pk=order.pk).filter(earlier).exists()


def _activate_on_purchase(order: Order, member: Member, lines, version) -> str | None:
    """
    Activate a member whose own order reaches the shop's minimum purchase (or the plan's points).

    The amount is merchandise after discounts, without delivery. Returns ``PURCHASE`` or ``POINTS``
    when this order activated them, otherwise ``None``.
    """
    locked = Member.objects.select_for_update().get(pk=member.pk)
    if locked.activated_at is not None or locked.status != MemberStatus.ACTIVE:
        return None
    net = sum(line.net_paise for line in lines)
    minimum = to_paise(get_site_settings().member_activation_min_amount)
    if minimum and net >= minimum:
        outcome, reason = PURCHASE, f"Order {order.order_number} of {format_inr(net)} reached the minimum purchase"
    elif version and version.activation_min_pv and personal_volume(locked) >= version.activation_min_pv:
        outcome, reason = POINTS, f"Reached {version.activation_min_pv} personal volume"
    else:
        return None
    members.activate(locked, reason=reason)
    PurchaseActivation.objects.create(member=locked, order=order, net_paise=net)
    return outcome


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

    activated_by = None
    if attribution.kind == AttributionKind.SELF:
        activated_by = _activate_on_purchase(order, member, lines, version)
    elif version and version.activation_min_pv and not member.activated_at:
        if personal_volume(member) >= version.activation_min_pv:
            members.activate(member, reason=f"Reached {version.activation_min_pv} personal volume")
    member.refresh_from_db()
    if activated_by:
        pairs.record_activation(member)  # counted in the rows whatever the plan, so counters stay true
    if version is None:
        return run

    if activated_by == PURCHASE:
        joining.pay_joining(run, member, version)
    if version.referral_enabled:
        repurchase = attribution.kind == AttributionKind.SELF and is_repurchase(order, member)
        minimum = to_paise(get_site_settings().repurchase_min_amount)
        if version.referral_repurchase_only and not repurchase:
            run.note = "Referral commission is paid on repurchases, not on a member's first purchase."
            run.save(update_fields=["note"])
        elif repurchase and minimum and sum(line.net_paise for line in lines) < minimum:
            run.note = f"The order is below the repurchase minimum of {format_inr(minimum)}."
            run.save(update_fields=["note"])
        else:
            referral.pay_referral(run, attribution, lines)
            run.save(update_fields=["skipped"])
    if version.binary_enabled:
        binary.credit_volume(order, member, sum(line.bv_paise for line in lines if line.binary_eligible))
    if run.pv:
        publish("member.eligibility_changed", {"member_id": member.pk}, dedupe_key=f"pv:{order.pk}")
    return run
