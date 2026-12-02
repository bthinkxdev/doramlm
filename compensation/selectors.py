from __future__ import annotations

from django.db.models import F, Q, Sum
from django.db.models.functions import Coalesce
from django.utils import timezone

from compensation.models import (
    AttributionKind,
    Commission,
    CommissionKind,
    CommissionStatus,
    PersonalVolumeEntry,
    PlanStatus,
    PlanVersion,
    Requirement,
)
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
        .select_related("version", "version__plan", "order", "match", "entitlement")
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
