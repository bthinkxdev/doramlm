from __future__ import annotations

from decimal import Decimal

from django.db.models import Count, F, Max, Min, Q, Sum
from django.db.models.functions import Coalesce
from django.utils import timezone

from compensation.models import (
    AttributionKind,
    Commission,
    CommissionKind,
    CommissionStatus,
    PairCompletion,
    PairCounter,
    PairStatus,
    PersonalVolumeEntry,
    PlanStatus,
    PlanVersion,
    PurchaseActivation,
    Requirement,
)
from compensation.pair_math import next_monday
from members.models import KycStatus, Member, MemberStatus


def active_version(at=None) -> PlanVersion | None:
    """The only plan version allowed to create new earnings, or None."""
    at = at or timezone.now()
    return (
        PlanVersion.objects.filter(status=PlanStatus.ACTIVE, effective_from__lte=at)
        .filter(Q(effective_to__isnull=True) | Q(effective_to__gt=at))
        .select_related("plan")
        .first()
    )


def personal_volume(member: Member) -> int:
    return PersonalVolumeEntry.objects.filter(member=member).aggregate(total=Coalesce(Sum("pv"), 0))["total"]


def ineligibility_reason(member: Member, requirement: str, *, min_pv: int = 0) -> str:
    """Empty string when the member qualifies; otherwise why not (stored for transparency)."""
    if member.status != MemberStatus.ACTIVE:
        return "account not in good standing"
    if requirement in (Requirement.ACTIVATED, Requirement.KYC_VERIFIED) and not member.activated_at:
        return "not activated"
    if requirement == Requirement.KYC_VERIFIED and member.kyc_status != KycStatus.VERIFIED:
        return "identity not verified"
    if min_pv and personal_volume(member) < min_pv:
        return f"personal volume below {min_pv}"
    return ""


def commissions_for(member: Member):
    return (
        Commission.objects.filter(beneficiary=member)
        .select_related("version", "version__plan", "order", "match", "entitlement", "pair_settlement", "source_member")
        .order_by("-id")
    )


def _referral_from_team(member: Member):
    """Referral commission ``member`` earned on their team's own purchases (retail referrals are not team)."""
    return Commission.objects.filter(
        beneficiary=member, kind=CommissionKind.REFERRAL, order__attribution__kind=AttributionKind.SELF
    )


def _net(field: str = "amount_paise", **filters):
    """Amount earned after reversals, summed."""
    return Coalesce(Sum(F(field) - F("reversed_paise"), **filters), 0)


def referral_earned_by_member(member: Member, source_ids) -> dict[int, dict[str, int]]:
    """source member id -> what ``member`` earned from that person (net of reversals) and how much is still held."""
    rows = (
        _referral_from_team(member)
        .filter(order__attribution__member_id__in=list(source_ids))
        .values("order__attribution__member_id")
        .annotate(earned=_net(), held=_net(filter=Q(status=CommissionStatus.PENDING)))
    )
    return {r["order__attribution__member_id"]: {"earned": r["earned"], "held": r["held"]} for r in rows}


def referral_earned_by_depth(member: Member, node_path: str) -> dict[int, dict[str, int]]:
    """Sponsor-tree depth of the paying member -> what ``member`` earned from everyone at that depth."""
    prefix = "order__attribution__member__sponsor_node"
    rows = (
        _referral_from_team(member)
        .filter(**{f"{prefix}__path__startswith": node_path})
        .values(f"{prefix}__depth")
        .annotate(earned=_net(), held=_net(filter=Q(status=CommissionStatus.PENDING)))
    )
    return {r[f"{prefix}__depth"]: {"earned": r["earned"], "held": r["held"]} for r in rows}


# --- what a member sees of their income -------------------------------------------------------------
def pair_summary(member: Member, version: PlanVersion | None = None) -> dict:
    """Pair counts, what has been paid and what waits, and the next Monday."""
    counters = list(PairCounter.objects.filter(member=member).order_by("row"))
    by_status = {
        row["status"]: row
        for row in PairCompletion.objects.filter(member=member)
        .values("status")
        .annotate(pairs=Count("id"), amount=Coalesce(Sum("rate_paise"), 0))
        .order_by()
    }

    def figure(status: str, key: str) -> int:
        return by_status.get(status, {}).get(key, 0)

    version = version or active_version()
    return {
        "rows": [
            {
                "row": c.row,
                "left": c.left,
                "right": c.right,
                "pairs": c.pairs,
                "alone": abs(c.left - c.right),
                "alone_side": "left" if c.left > c.right else "right" if c.right > c.left else "",
            }
            for c in counters
            if c.left or c.right
        ],
        "left": sum(c.left for c in counters),
        "right": sum(c.right for c in counters),
        "pairs": sum(c.pairs for c in counters),
        "paid_pairs": figure(PairStatus.SETTLED, "pairs"),
        "paid_paise": figure(PairStatus.SETTLED, "amount"),
        "waiting_pairs": figure(PairStatus.OPEN, "pairs"),
        "waiting_paise": figure(PairStatus.OPEN, "amount"),
        "cap": version.pair_weekly_cap if version and version.pair_enabled else 0,
        "rate_paise": version.pair_rate_paise if version and version.pair_enabled else 0,
        "enabled": bool(version and version.pair_enabled),
        "next_monday": next_monday(timezone.localdate()),
    }


def joining_summary(member: Member) -> dict:
    row = Commission.objects.filter(beneficiary=member, kind=CommissionKind.JOINING).aggregate(
        count=Count("id"), earned=_net()
    )
    return {"count": row["count"], "earned_paise": row["earned"]}


def repurchase_summary(member: Member) -> dict:
    """Referral commission on the team's purchases: earned, still held, and when the next part is paid."""
    queryset = _referral_from_team(member)
    row = queryset.aggregate(earned=_net(), held=_net(filter=Q(status=CommissionStatus.PENDING)))
    due = queryset.filter(status=CommissionStatus.PENDING).aggregate(first=Min("available_at"))["first"]
    return {"earned_paise": row["earned"], "held_paise": row["held"], "next_payout": due}


def paid_orders(member: Member):
    """The member's own paid orders, leaving out the ones since cancelled or fully refunded."""
    from orders.models import Order, OrderStatus, PaymentState

    return Order.objects.filter(customer_profile__user=member.user, paid_at__isnull=False).exclude(
        Q(order_status__in=[OrderStatus.CANCELLED, OrderStatus.REFUNDED]) | Q(payment_state=PaymentState.REFUNDED)
    )


def commission_status(member: Member) -> dict:
    """What the member has earned by stage: still held, eligible but waiting for its pay day, and settled."""
    row = Commission.objects.filter(beneficiary=member).aggregate(
        pending=_net(filter=Q(status=CommissionStatus.PENDING)), settled=_net(filter=Q(status=CommissionStatus.RELEASED))
    )
    return {"pending_paise": row["pending"], "settled_paise": row["settled"], "eligible_paise": pair_summary(member)["waiting_paise"]}


def purchase_summary(member: Member) -> dict:
    """The member's own paid orders, with the latest few listed."""
    from orders.models import Order

    paid = paid_orders(member)
    row = paid.aggregate(count=Count("id"), spent=Sum("total_amount"), last=Max("paid_at"))
    history = list(
        Order.objects.filter(customer_profile__user=member.user, paid_at__isnull=False).order_by("-paid_at", "-pk")[:8]
    )
    activation = PurchaseActivation.objects.select_related("order").filter(member=member).first()
    return {
        "count": row["count"],
        "spent": row["spent"] or Decimal("0.00"),
        "last_paid_at": row["last"],
        "history": history,
        "activation_order": activation.order if activation else None,
        "activation_paise": activation.net_paise if activation else 0,
    }
