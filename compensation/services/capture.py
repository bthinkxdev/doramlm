"""Snapshot what an order is worth to the network at the moment it is created."""

from __future__ import annotations

from django.db import transaction

from compensation.models import (
    AttributionKind,
    OrderAttribution,
    OrderLineCompensation,
    ProductCompensation,
)
from core.money import apply_bps, prorate, to_paise
from members.models import Member, MemberStatus


def attribution_for(buyer_user, referral_code: str) -> tuple[Member, str] | None:
    """
    A signed-in member's purchase counts as their own. Otherwise an active referrer, if any,
    is credited. Buying never creates a membership.
    """
    if buyer_user is not None and buyer_user.is_authenticated:
        own = Member.objects.filter(user=buyer_user).first()
        if own is not None:
            return (own, AttributionKind.SELF) if own.status == MemberStatus.ACTIVE else None
    if referral_code:
        from members.services import find_by_code

        referrer = find_by_code(referral_code)
        if referrer is not None and referrer.status == MemberStatus.ACTIVE:
            return referrer, AttributionKind.REFERRAL
    return None


@transaction.atomic
def snapshot_order(order, *, attribution: tuple[Member, str] | None) -> None:
    """
    Record eligibility and values per line, net of every order-level discount, so discounts
    (coupons and tokens) never generate commission.
    """
    items = list(order.items.all())
    gross = {item.pk: to_paise(item.unit_price) * item.quantity for item in items}
    subtotal = sum(gross.values())
    discount = min(to_paise(order.coupon_discount) + to_paise(order.token_discount), subtotal)
    configs = {
        config.product_id: config
        for config in ProductCompensation.objects.filter(product_id__in=[item.product_id for item in items])
    }
    OrderLineCompensation.objects.filter(order_item__order=order).delete()
    for item in items:
        line_gross = gross[item.pk]
        # Round each discount share up so the commissionable total is never overstated.
        share = -(-discount * line_gross // subtotal) if subtotal else 0
        net = max(line_gross - share, 0)
        config = configs.get(item.product_id)
        # A product with no settings earns referral commission on its whole price; volume needs settings.
        referral = config.referral_eligible if config else True
        commissionable_bps = config.commissionable_bps if config else 10_000
        binary = bool(config and config.binary_eligible)
        OrderLineCompensation.objects.create(
            order_item=item,
            quantity=item.quantity,
            net_paise=net,
            referral_eligible=referral,
            commissionable_paise=apply_bps(net, commissionable_bps) if referral else 0,
            binary_eligible=binary,
            bv_paise=prorate(config.bv_paise * item.quantity, net, line_gross) if binary else 0,
            pv=prorate(config.pv * item.quantity, net, line_gross) if config else 0,
        )
    OrderAttribution.objects.filter(order=order).delete()
    if attribution:
        member, kind = attribution
        OrderAttribution.objects.create(order=order, member=member, kind=kind)
