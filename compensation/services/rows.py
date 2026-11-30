"""
Row qualification: row ``n`` of a member is the set of positions exactly ``n`` levels below them
and completes only when all ``2**n`` of those positions qualify.
"""

from __future__ import annotations

from datetime import timedelta

from django.db import transaction
from django.db.models import Count, Q, Sum
from django.db.models.functions import Coalesce
from django.utils import timezone

from compensation.models import (
    CommissionKind,
    EntitlementStatus,
    PlanVersion,
    RewardType,
    RowCriterion,
    RowEntitlement,
    RowEvent,
    RowProgress,
    RowReversalPolicy,
    RowRule,
)
from compensation.selectors import active_version, ineligibility_reason
from compensation.services.earnings import create_earning, reverse_to
from events.services import publish
from members.models import KycStatus, Member, MemberStatus
from network.models import BinaryPosition
from tokens import services as tokens
from tokens.models import TokenEntryType


def count_row(position: BinaryPosition, rule: RowRule) -> tuple[int, int]:
    """(occupied, qualified) positions in one row below ``position``."""
    row = BinaryPosition.objects.filter(
        path__startswith=position.path, depth=position.depth + rule.row_number
    )
    occupied = row.count()
    good = Q(member__status=MemberStatus.ACTIVE)
    criterion = rule.criterion
    if criterion == RowCriterion.OCCUPIED:
        return occupied, occupied
    if criterion == RowCriterion.REGISTERED:
        return occupied, row.filter(good).count()
    if criterion == RowCriterion.VERIFIED:
        return occupied, row.filter(good, member__kyc_status=KycStatus.VERIFIED).count()
    if criterion == RowCriterion.ACTIVATED:
        return occupied, row.filter(good, member__activated_at__isnull=False).count()
    qualified = (
        row.filter(good)
        .annotate(total_pv=Coalesce(Sum("member__personal_volume__pv"), 0))
        .filter(total_pv__gte=max(rule.min_pv, 1))
        .aggregate(n=Count("id"))["n"]
    )
    return occupied, qualified


def _within_window(rule: RowRule, now) -> bool:
    return (rule.starts_at is None or rule.starts_at <= now) and (rule.ends_at is None or now < rule.ends_at)


@transaction.atomic
def evaluate_row(member: Member, version: PlanVersion, rule: RowRule) -> RowProgress | None:
    position = BinaryPosition.objects.filter(member=member).first()
    if position is None:
        return None
    required = rule.required_positions
    RowProgress.objects.get_or_create(
        member=member, version=version, row_number=rule.row_number, defaults={"required": required}
    )
    # Serialises concurrent evaluations of the same member and row.
    progress = RowProgress.objects.select_for_update().get(
        member=member, version=version, row_number=rule.row_number
    )
    progress.occupied, progress.qualified = count_row(position, rule)
    progress.required = required
    now = timezone.now()
    complete = progress.qualified >= required

    if complete and progress.completed_at is None:
        progress.completed_at = now
        _log(member, version, rule, "completed", progress)
        publish(
            "row.completed",
            {"member_id": member.pk, "row": rule.row_number},
            dedupe_key=f"row:{member.pk}:{version.pk}:{rule.row_number}:{now.timestamp()}",
        )
    elif not complete and progress.completed_at is not None:
        progress.completed_at = None
        _log(member, version, rule, "revoked", progress)
        if version.row_reversal_policy == RowReversalPolicy.REVERSE:
            _reverse_reward(member, rule.row_number)
    progress.save()

    if complete:
        _grant_if_due(member, version, rule, now)
    return progress


def _log(member, version, rule, kind: str, progress) -> RowEvent:
    return RowEvent.objects.create(
        member=member,
        version=version,
        row_number=rule.row_number,
        kind=kind,
        qualified=progress.qualified,
        required=progress.required,
    )


def _grant_if_due(member: Member, version: PlanVersion, rule: RowRule, now) -> RowEntitlement | None:
    if rule.reward_type == RewardType.NONE or not _within_window(rule, now):
        return None
    member = Member.objects.select_for_update().get(pk=member.pk)
    if RowEntitlement.objects.filter(
        member=member, row_number=rule.row_number, status=EntitlementStatus.GRANTED
    ).exists():
        return None
    if ineligibility_reason(member, rule.beneficiary_requirement):
        return None  # granted by a later evaluation once the member qualifies
    event = RowEvent.objects.filter(
        member=member, version=version, row_number=rule.row_number, kind="completed"
    ).first()
    entitlement = RowEntitlement.objects.create(
        member=member,
        row_number=rule.row_number,
        version=version,
        event=event,
        reward_type=rule.reward_type,
        reward_amount=rule.reward_amount,
    )
    description = f"Row {rule.row_number} reward"
    if rule.reward_type == RewardType.CASH:
        create_earning(
            kind=CommissionKind.ROW,
            beneficiary=member,
            version=version,
            amount_paise=rule.reward_amount,
            key=f"row-reward:{entitlement.pk}",
            description=description,
            source=entitlement,
            entitlement=entitlement,
        )
    else:
        expires = now + timedelta(days=rule.token_expiry_days) if rule.token_expiry_days else None
        entitlement.token_entry = tokens.credit(
            member,
            rule.reward_amount,
            entry_type=TokenEntryType.ROW_REWARD,
            key=f"row-reward:{entitlement.pk}",
            description=description,
            expires_at=expires,
            source=entitlement,
        )
        entitlement.save(update_fields=["token_entry", "updated_at"])
    return entitlement


def _reverse_reward(member: Member, row_number: int) -> None:
    entitlement = (
        RowEntitlement.objects.select_for_update()
        .filter(member=member, row_number=row_number, status=EntitlementStatus.GRANTED)
        .first()
    )
    if entitlement is None:
        return
    reference = f"row-revoked:{entitlement.pk}"
    if entitlement.reward_type == RewardType.CASH:
        commission = entitlement.commission
        reverse_to(
            commission.pk, commission.amount_paise, reference=reference, description="Row no longer qualifies"
        )
    elif entitlement.token_entry_id:
        tokens.reverse_credit(entitlement.token_entry, key=reference, description="Row no longer qualifies")
    entitlement.status = EntitlementStatus.REVERSED
    entitlement.save(update_fields=["status", "updated_at"])


def evaluate_after_change(member_id: int) -> None:
    """
    Re-evaluate everything one member's change can affect: row ``d`` of the ancestor ``d`` levels
    up, and the member's own rows (their eligibility to be rewarded may have changed).
    """
    version = active_version()
    if version is None or not version.rows_enabled:
        return
    rules = {rule.row_number: rule for rule in version.row_rules.all()}
    position = BinaryPosition.objects.filter(member_id=member_id).select_related("member").first()
    if position is None or not rules:
        return
    max_row = max(rules)
    paths = {position.path[: position.depth - d]: d for d in range(1, min(max_row, position.depth) + 1)}
    ancestors = BinaryPosition.objects.filter(path__in=list(paths)).select_related("member").order_by("depth")
    for ancestor in ancestors:
        rule = rules.get(paths[ancestor.path])
        if rule:
            evaluate_row(ancestor.member, version, rule)
    for rule in rules.values():
        evaluate_row(position.member, version, rule)


def evaluate_member(member: Member) -> list[RowProgress]:
    """Full recalculation of one member's rows (reconciliation and activation of a new plan)."""
    version = active_version()
    if version is None or not version.rows_enabled:
        return []
    return [p for rule in version.row_rules.all() if (p := evaluate_row(member, version, rule))]
