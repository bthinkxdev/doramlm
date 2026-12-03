"""Referral commission along the sponsor tree."""

from __future__ import annotations

from django.utils import timezone

from compensation.models import (
    AttributionKind,
    CommissionKind,
    CommissionRun,
    PlanVersion,
    UnqualifiedRule,
)
from compensation.selectors import ineligibility_reason
from compensation.services.earnings import create_earning, referral_available_at
from core.money import apply_bps
from members.models import Member
from network.models import SponsorNode


def _upline(attributed: Member, kind: str, version: PlanVersion) -> list[Member]:
    """Candidates for level 1, 2, 3 ... nearest first."""
    node = SponsorNode.objects.filter(member=attributed).first()
    if node is None:
        return []
    ids = node.ancestor_ids()
    if kind == AttributionKind.REFERRAL and version.retail_referrer_is_level_one:
        ids = [attributed.pk, *ids]
    members = Member.objects.in_bulk(ids)
    return [members[pk] for pk in ids if pk in members]


def _level_amounts(version: PlanVersion, lines) -> dict[int, tuple[int, int, int]]:
    """level -> (amount, base, effective rate). Category rules override the general rule."""
    general: dict[int, int] = {}
    specific: dict[tuple[int, int], int] = {}
    for rule in version.referral_rules.all():
        if rule.category_id is None:
            general[rule.level] = rule.rate_bps
        else:
            specific[(rule.level, rule.category_id)] = rule.rate_bps
    levels = sorted(set(general) | {level for level, _ in specific})
    result = {}
    for level in levels:
        amount = base = 0
        for line in lines:
            category_id = line.order_item.product.category_id
            rate = specific.get((level, category_id), general.get(level, 0))
            if rate:
                amount += apply_bps(line.commissionable_paise, rate)
                base += line.commissionable_paise
        rate = amount * 10_000 // base if base else 0
        result[level] = (amount, base, rate)
    return result


def pay_referral(run: CommissionRun, attribution, lines) -> None:
    version = run.version
    lines = [line for line in lines if line.referral_eligible and line.commissionable_paise > 0]
    if not lines:
        return
    total_base = sum(line.commissionable_paise for line in lines)
    remaining_pool = apply_bps(total_base, version.referral_max_total_bps)
    candidates = _upline(attribution.member, attribution.kind, version)
    compress = version.referral_unqualified_rule == UnqualifiedRule.COMPRESS
    position = 0
    available_at = referral_available_at(version, timezone.now())

    for level, (amount, base, rate) in _level_amounts(version, lines).items():
        beneficiary = None
        if compress:
            while position < len(candidates):
                candidate = candidates[position]
                position += 1
                reason = ineligibility_reason(
                    candidate, version.referral_requirement, min_pv=version.referral_min_pv
                )
                if not reason:
                    beneficiary = candidate
                    break
                run.skipped.append({"level": level, "member": candidate.member_id, "reason": reason})
        elif level - 1 < len(candidates):
            candidate = candidates[level - 1]
            reason = ineligibility_reason(candidate, version.referral_requirement, min_pv=version.referral_min_pv)
            if reason:
                run.skipped.append({"level": level, "member": candidate.member_id, "reason": reason})
                continue
            beneficiary = candidate
        if beneficiary is None:
            run.skipped.append({"level": level, "member": None, "reason": "no sponsor at this level"})
            continue
        if version.referral_max_per_order_paise:
            amount = min(amount, version.referral_max_per_order_paise)
        amount = min(amount, remaining_pool)
        if amount <= 0:
            run.skipped.append({"level": level, "member": beneficiary.member_id, "reason": "no commission due or limit reached"})
            continue
        remaining_pool -= amount
        create_earning(
            kind=CommissionKind.REFERRAL,
            beneficiary=beneficiary,
            version=version,
            amount_paise=amount,
            key=f"referral:{run.order_id}:{level}:{beneficiary.pk}",
            description=f"Level {level} referral commission, order {run.order.order_number}",
            source=run.order,
            order=run.order,
            run=run,
            available_at=available_at,
            level=level,
            base_paise=base,
            rate_bps=rate,
        )
