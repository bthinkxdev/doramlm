"""
Binary business volume and matching.

Volume lots are consumed first-in first-out. Each consumption is recorded as an allocation, so a
refund can undo exactly the portion of a match that the refunded sale paid for.
"""

from __future__ import annotations

from datetime import date

from django.db import transaction
from django.db.models import F, Sum
from django.db.models.functions import Coalesce
from django.utils import timezone

from compensation.models import (
    BinaryAccount,
    BinaryAllocation,
    BinaryMatch,
    BinaryVolumeEntry,
    CommissionKind,
    Cycle,
    PlanVersion,
    VolumeType,
)
from compensation.selectors import active_version, ineligibility_reason
from compensation.services.earnings import create_earning, reverse_to
from core.money import BPS_DENOMINATOR, apply_bps, prorate
from members.models import Member
from network.models import BinaryPosition

_FIELD = {"L": "left_paise", "R": "right_paise"}


def _lock_accounts(member_ids: list[int]) -> dict[int, BinaryAccount]:
    """Create missing accounts, then lock all of them in a stable order."""
    existing = set(BinaryAccount.objects.filter(member_id__in=member_ids).values_list("member_id", flat=True))
    BinaryAccount.objects.bulk_create(
        [BinaryAccount(member_id=pk) for pk in member_ids if pk not in existing], ignore_conflicts=True
    )
    return {
        account.member_id: account
        for account in BinaryAccount.objects.select_for_update().filter(member_id__in=member_ids).order_by("member_id")
    }


@transaction.atomic
def credit_volume(order, source_member: Member, amount_paise: int) -> int:
    """Add a sale's volume to the correct leg of every placement ancestor. Returns ancestors credited."""
    position = BinaryPosition.objects.filter(member=source_member).first()
    if position is None or amount_paise <= 0 or position.depth == 0:
        return 0
    ancestors = list(
        BinaryPosition.objects.filter(path__in=position.ancestor_paths()).values_list("member_id", "depth")
    )
    accounts = _lock_accounts([member_id for member_id, _ in ancestors])
    done = set(
        BinaryVolumeEntry.objects.filter(order=order, entry_type=VolumeType.CREDIT).values_list("member_id", flat=True)
    )
    entries = []
    for member_id, depth in ancestors:
        if member_id in done:
            continue
        side = position.path[depth]
        entries.append(
            BinaryVolumeEntry(
                member_id=member_id,
                side=side,
                entry_type=VolumeType.CREDIT,
                amount_paise=amount_paise,
                order=order,
                source_member=source_member,
                idempotency_key=f"bv:{order.pk}:{member_id}",
            )
        )
        account = accounts[member_id]
        setattr(account, _FIELD[side], getattr(account, _FIELD[side]) + amount_paise)
    BinaryVolumeEntry.objects.bulk_create(entries)
    BinaryAccount.objects.bulk_update(accounts.values(), ["left_paise", "right_paise"])
    return len(entries)


def _open_credits(member_id: int, side: str):
    """Unconsumed (credit, free amount) pairs, oldest first."""
    credits = (
        BinaryVolumeEntry.objects.filter(member_id=member_id, side=side, entry_type=VolumeType.CREDIT)
        .order_by("id")
    )
    allocated = dict(
        BinaryAllocation.objects.filter(credit__member_id=member_id, credit__side=side)
        .values_list("credit_id")
        .annotate(total=Sum(F("amount_paise") - F("released_paise")))
        .order_by()
    )
    reversed_ = dict(
        BinaryVolumeEntry.objects.filter(member_id=member_id, side=side, entry_type=VolumeType.REVERSAL)
        .values_list("reverses_id")
        .annotate(total=Sum("amount_paise"))
        .order_by()
    )
    for credit in credits.iterator():
        free = credit.amount_paise - allocated.get(credit.pk, 0) + reversed_.get(credit.pk, 0)
        if free > 0:
            yield credit, free


def _consume(account: BinaryAccount, side: str, amount: int, *, match, key: str) -> None:
    needed = amount
    for credit, free in _open_credits(account.member_id, side):
        if needed == 0:
            break
        take = min(free, needed)
        BinaryAllocation.objects.create(credit=credit, match=match, amount_paise=take)
        needed -= take
    if needed:
        raise RuntimeError(f"Binary volume of member {account.member_id} is inconsistent")
    BinaryVolumeEntry.objects.create(
        member_id=account.member_id,
        side=side,
        entry_type=VolumeType.MATCH if match else VolumeType.FLUSH,
        amount_paise=-amount,
        match=match,
        idempotency_key=key,
    )
    setattr(account, _FIELD[side], getattr(account, _FIELD[side]) - amount)


def cycle_key(version: PlanVersion, day: date) -> str:
    if version.binary_cycle == Cycle.WEEKLY:
        year, week, _ = day.isocalendar()
        return f"{year}-W{week:02d}"
    return day.isoformat()


def _has_direct_on_each_leg(member: Member) -> bool:
    position = BinaryPosition.objects.get(member=member)
    directs = member.direct_sponsored.filter(member__activated_at__isnull=False)
    return all(
        directs.filter(member__position__path__startswith=position.path + side).exists() for side in ("L", "R")
    )


def plan_match(version: PlanVersion, left: int, right: int) -> tuple[int, int, int, bool]:
    """Pure calculation: (left used, right used, commission, capped)."""
    left_ratio, right_ratio = version.binary_left_ratio, version.binary_right_ratio
    step = version.binary_match_step_paise
    units = min(left // left_ratio, right // right_ratio)
    units -= units % step
    if units <= 0 or version.binary_rate_bps == 0:
        return 0, 0, 0, False
    weak_ratio = min(left_ratio, right_ratio)
    commission = apply_bps(units * weak_ratio, version.binary_rate_bps)
    capped = False
    cap = version.binary_cap_paise
    if cap and commission > cap:
        capped = True
        if not version.binary_cap_flushes_volume:
            allowed = cap * BPS_DENOMINATOR // (version.binary_rate_bps * weak_ratio)
            units = allowed - allowed % step
            commission = apply_bps(units * weak_ratio, version.binary_rate_bps)
        else:
            commission = cap
    if units <= 0 or commission <= 0:
        return 0, 0, 0, capped
    return units * left_ratio, units * right_ratio, commission, capped


@transaction.atomic
def match_member(member_id: int, version: PlanVersion, key: str) -> BinaryMatch | None:
    """At most one match per member per cycle, enforced by a unique constraint."""
    member = Member.objects.get(pk=member_id)
    account = _lock_accounts([member_id])[member_id]
    if BinaryMatch.objects.filter(member=member, cycle_key=key).exists():
        return None
    eligible = not ineligibility_reason(member, version.binary_requirement)
    if eligible and version.binary_needs_direct_each_leg:
        eligible = _has_direct_on_each_leg(member)

    match = None
    if eligible:
        left, right, commission, capped = plan_match(version, account.left_paise, account.right_paise)
        if left and right:
            match = BinaryMatch.objects.create(
                member=member,
                version=version,
                cycle_key=key,
                left_paise=left,
                right_paise=right,
                matched_paise=min(left, right),
                commission_paise=commission,
                capped=capped,
            )
            _consume(account, "L", left, match=match, key=f"match:{match.pk}:L")
            _consume(account, "R", right, match=match, key=f"match:{match.pk}:R")
            create_earning(
                kind=CommissionKind.BINARY,
                beneficiary=member,
                version=version,
                amount_paise=commission,
                key=f"binary:{match.pk}",
                description=f"Binary matching commission, cycle {key}",
                source=match,
                match=match,
                base_paise=min(left, right),
                rate_bps=version.binary_rate_bps,
            )
    if not version.binary_carry_forward:
        for side in ("L", "R"):
            leftover = getattr(account, _FIELD[side])
            if leftover > 0:
                _consume(account, side, leftover, match=None, key=f"flush:{member_id}:{side}:{key}")
    account.save(update_fields=["left_paise", "right_paise"])
    return match


def run_matching(day: date | None = None) -> int:
    """Match every member with volume. Safe to re-run for the same cycle."""
    version = active_version()
    if version is None or not version.binary_enabled:
        return 0
    day = day or timezone.localdate()
    key = cycle_key(version, day)
    queryset = BinaryAccount.objects.all()
    if version.binary_carry_forward:
        queryset = queryset.filter(left_paise__gt=0, right_paise__gt=0)
    else:
        queryset = queryset.exclude(left_paise=0, right_paise=0)
    matched = 0
    for member_id in list(queryset.values_list("member_id", flat=True)):
        if match_member(member_id, version, key):
            matched += 1
    return matched


def _release_allocations(match, side: str, amount: int) -> int:
    """Free ``amount`` of one leg's volume previously consumed by ``match`` (newest lots first)."""
    needed = amount
    allocations = (
        BinaryAllocation.objects.select_for_update(of=("self",))
        .filter(match=match, credit__side=side, released_paise__lt=F("amount_paise"))
        .order_by("-id")
    )
    for allocation in allocations:
        if needed == 0:
            break
        take = min(allocation.amount_paise - allocation.released_paise, needed)
        allocation.released_paise += take
        allocation.save(update_fields=["released_paise"])
        needed -= take
    return amount - needed


def _undo_match(account: BinaryAccount, allocation: BinaryAllocation, take: int, *, key: str, reference: str) -> None:
    """Undo ``take`` of one allocation: free both legs proportionally and claw back commission."""
    side = allocation.credit.side
    other = "R" if side == "L" else "L"
    allocation.released_paise += take
    allocation.save(update_fields=["released_paise"])
    restored = {side: take}
    match = allocation.match
    if match is not None:
        consumed = {"L": match.left_paise, "R": match.right_paise}
        reversed_ = {"L": match.left_reversed_paise, "R": match.right_reversed_paise}
        reversed_[side] = min(reversed_[side] + take, consumed[side])
        other_target = prorate(consumed[other], reversed_[side], consumed[side])
        other_amount = max(other_target - reversed_[other], 0)
        if other_amount:
            restored[other] = _release_allocations(match, other, other_amount)
            reversed_[other] += restored[other]
        match.left_reversed_paise, match.right_reversed_paise = reversed_["L"], reversed_["R"]
        match.save(update_fields=["left_reversed_paise", "right_reversed_paise"])
        commission = getattr(match, "commission", None)
        if commission is not None:
            share = max(
                prorate(commission.amount_paise, reversed_["L"], consumed["L"]),
                prorate(commission.amount_paise, reversed_["R"], consumed["R"]),
            )
            reverse_to(
                commission.pk,
                share,
                reference=f"{reference}:match{match.pk}",
                description="Binary commission reversed after a refund",
            )
    for leg, amount in restored.items():
        if amount:
            BinaryVolumeEntry.objects.create(
                member_id=account.member_id,
                side=leg,
                entry_type=VolumeType.RESTORE,
                amount_paise=amount,
                match=match,
                idempotency_key=f"{key}:restore:{allocation.pk}:{leg}",
            )
            setattr(account, _FIELD[leg], getattr(account, _FIELD[leg]) + amount)


@transaction.atomic
def reverse_order_volume(order, refunded_bv: int, total_bv: int, *, reference: str) -> None:
    """Bring reversed volume for an order up to the refunded share, for every ancestor."""
    credits = list(
        BinaryVolumeEntry.objects.filter(order=order, entry_type=VolumeType.CREDIT).order_by("member_id")
    )
    if not credits or total_bv <= 0:
        return
    accounts = _lock_accounts([credit.member_id for credit in credits])
    for credit in credits:
        account = accounts[credit.member_id]
        already = -BinaryVolumeEntry.objects.filter(reverses=credit, entry_type=VolumeType.REVERSAL).aggregate(
            total=Coalesce(Sum("amount_paise"), 0)
        )["total"]
        delta = prorate(credit.amount_paise, refunded_bv, total_bv) - already
        if delta <= 0:
            continue
        key = f"{reference}:{credit.pk}"
        allocated = credit.allocations.aggregate(
            total=Coalesce(Sum(F("amount_paise") - F("released_paise")), 0)
        )["total"]
        free = credit.amount_paise - already - allocated
        needed = delta - min(free, delta)
        if needed:
            for allocation in (
                BinaryAllocation.objects.select_for_update(of=("self",))
                .select_related("credit", "match", "match__commission")
                .filter(credit=credit, released_paise__lt=F("amount_paise"))
                .order_by("-id")
            ):
                if needed == 0:
                    break
                allocation.refresh_from_db(fields=["released_paise"])
                take = min(allocation.amount_paise - allocation.released_paise, needed)
                if take:
                    _undo_match(account, allocation, take, key=key, reference=reference)
                    needed -= take
        BinaryVolumeEntry.objects.create(
            member_id=credit.member_id,
            side=credit.side,
            entry_type=VolumeType.REVERSAL,
            amount_paise=-delta,
            order=order,
            reverses=credit,
            idempotency_key=f"{key}:reversal",
        )
        setattr(account, _FIELD[credit.side], getattr(account, _FIELD[credit.side]) - delta)
        account.save(update_fields=["left_paise", "right_paise"])
