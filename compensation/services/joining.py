"""The joining bonus: a flat amount to the sponsor when a member they referred is activated by a purchase."""

from __future__ import annotations

from django.utils import timezone

from compensation.models import Commission, CommissionKind, CommissionRun, PlanVersion
from compensation.selectors import ineligibility_reason
from compensation.services import earnings
from members.models import Member
from network.models import SponsorNode


def pay_joining(run: CommissionRun, member: Member, version: PlanVersion) -> Commission | None:
    """
    Pay ``member``'s sponsor the plan's joining bonus, available at once. Once per member, ever.

    A sponsor who does not qualify is skipped and the reason is kept on the run; the bonus is not
    paid later, because it belongs to the moment of activation.
    """
    if not version.joining_enabled or version.joining_bonus_paise <= 0:
        return None
    if Commission.objects.filter(kind=CommissionKind.JOINING, source_member=member).exists():
        return None
    node = SponsorNode.objects.select_related("sponsor").filter(member=member).first()
    sponsor = node.sponsor if node is not None else None
    if sponsor is None:
        return None
    reason = ineligibility_reason(sponsor, version.joining_requirement)
    if reason:
        run.skipped.append({"level": "joining", "member": sponsor.member_id, "reason": reason})
        run.save(update_fields=["skipped"])
        return None
    now = timezone.now()
    commission = earnings.create_earning(
        kind=CommissionKind.JOINING,
        beneficiary=sponsor,
        version=version,
        amount_paise=version.joining_bonus_paise,
        key=f"joining:{member.pk}",
        description=f"Joining bonus: {member.member_id} was activated",
        source=run.order,
        order=run.order,
        run=run,
        source_member=member,
        available_at=now,
    )
    earnings.release_one(commission.pk, now=now)
    return commission
