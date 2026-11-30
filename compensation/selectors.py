from __future__ import annotations

from django.db.models import Q, Sum
from django.db.models.functions import Coalesce
from django.utils import timezone

from compensation.models import (
    Commission,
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
