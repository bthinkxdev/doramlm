"""
Row-based pair income.

* ``record_activation`` counts a newly activated member in every placement ancestor's rows and
  records each pair that completes.
* ``run_settlement`` pays, once each Monday, the pairs completed before that Monday, up to the
  plan's weekly cap. Pairs over the cap, and pairs of a member who does not qualify yet, wait.
"""

from __future__ import annotations

from datetime import date, datetime, time

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from compensation.models import (
    Commission,
    CommissionKind,
    PairCompletion,
    PairCounter,
    PairCredit,
    PairSettlement,
    PairStatus,
    PlanVersion,
    PurchaseActivation,
)
from compensation.pair_math import row_counts, week_start
from compensation.selectors import active_version, ineligibility_reason
from compensation.services import earnings
from members.models import Member
from network.models import BinaryPosition


def _payable_version(now) -> PlanVersion | None:
    version = active_version(now)
    return version if version is not None and version.pair_enabled and version.pair_rate_paise > 0 else None


def _lock_counters(rows_by_owner: dict[int, int]) -> dict[tuple[int, int], PairCounter]:
    """Create the missing counters of one activation, then lock them all in a fixed order."""
    PairCounter.objects.bulk_create(
        [PairCounter(member_id=owner, row=row) for owner, row in rows_by_owner.items()], ignore_conflicts=True
    )
    wanted = Q()
    for owner, row in rows_by_owner.items():
        wanted |= Q(member_id=owner, row=row)
    locked = PairCounter.objects.select_for_update().filter(wanted).order_by("pk")
    return {(c.member_id, c.row): c for c in locked}


@transaction.atomic
def record_activation(member: Member) -> int:
    """
    Count ``member`` once in every placement ancestor's row counters. Returns the pairs completed.

    Only members activated by a qualifying purchase count; one activated by hand does not.
    Safe to call again: the credit marker makes every later call do nothing.
    """
    locked = Member.objects.select_for_update().get(pk=member.pk)
    if locked.activated_at is None or not PurchaseActivation.objects.filter(member=locked).exists():
        return 0
    position = BinaryPosition.objects.filter(member=locked).first()
    if position is None:
        return 0
    _, created = PairCredit.objects.get_or_create(member=locked)
    if not created or position.depth == 0:
        return 0

    ancestors = {
        path: (member_id, depth)
        for path, member_id, depth in BinaryPosition.objects.filter(path__in=position.ancestor_paths()).values_list(
            "path", "member_id", "depth"
        )
    }
    rows_by_owner = {member_id: position.depth - depth for member_id, depth in ancestors.values()}
    counters = _lock_counters(rows_by_owner)

    now = timezone.now()
    version = _payable_version(now)
    completions = []
    for member_id, depth in ancestors.values():
        row = position.depth - depth
        counter = counters[(member_id, row)]
        before = counter.pairs
        if position.path[depth] == "L":
            counter.left += 1
        else:
            counter.right += 1
        if counter.pairs > before:
            completions.append(
                PairCompletion(
                    member_id=member_id,
                    row=row,
                    pair_number=counter.pairs,
                    trigger_member=locked,
                    version=version,
                    rate_paise=version.pair_rate_paise if version else 0,
                    status=PairStatus.OPEN if version else PairStatus.NOT_PAID,
                    completed_at=now,
                )
            )
    PairCounter.objects.bulk_update(counters.values(), ["left", "right"])
    PairCompletion.objects.bulk_create(completions)
    return len(completions)


def settle_member(member_id: int, version: PlanVersion, monday: date, *, now=None) -> Commission | None:
    """Pay one member the open pairs completed before ``monday``, once for that week."""
    now = now or timezone.now()
    cutoff = timezone.make_aware(datetime.combine(monday, time.min))
    week_key = monday.isoformat()
    with transaction.atomic():
        member = Member.objects.select_for_update().get(pk=member_id)
        if PairSettlement.objects.filter(member=member, week_key=week_key).exists():
            return None
        if ineligibility_reason(member, version.pair_requirement):
            return None  # the pairs wait; nothing is lost
        waiting = (
            PairCompletion.objects.select_for_update()
            .filter(member=member, status=PairStatus.OPEN, version__isnull=False, completed_at__lt=cutoff)
            .order_by("completed_at", "id")
        )
        due = list(waiting[: version.pair_weekly_cap] if version.pair_weekly_cap else waiting)
        amount = sum(pair.rate_paise for pair in due)
        if not due or amount <= 0:
            return None
        settlement = PairSettlement.objects.create(
            member=member, week_key=week_key, pairs=len(due), amount_paise=amount
        )
        PairCompletion.objects.filter(pk__in=[pair.pk for pair in due]).update(
            status=PairStatus.SETTLED, settlement=settlement
        )
        commission = earnings.create_earning(
            kind=CommissionKind.PAIR,
            beneficiary=member,
            version=version,
            amount_paise=amount,
            key=f"pair:{settlement.pk}",
            description=f"Pair income: {len(due)} pair{'s' if len(due) != 1 else ''}, week of {monday:%d %b %Y}",
            source=settlement,
            pair_settlement=settlement,
            available_at=now,
        )
        earnings.release_one(commission.pk, now=now)
        return commission


def run_settlement(today: date | None = None) -> int:
    """
    The Monday payment. Run it any day of the week: it pays that week's Monday once and a repeat
    changes nothing. Returns how many members were paid.
    """
    now = timezone.now()
    version = _payable_version(now)
    if version is None:
        return 0
    monday = week_start(today or timezone.localdate())
    cutoff = timezone.make_aware(datetime.combine(monday, time.min))
    already = PairSettlement.objects.filter(week_key=monday.isoformat()).values("member_id")
    member_ids = list(
        PairCompletion.objects.filter(status=PairStatus.OPEN, version__isnull=False, completed_at__lt=cutoff)
        .exclude(member_id__in=already)
        .order_by("member_id")
        .values_list("member_id", flat=True)
        .distinct()
    )
    return sum(1 for member_id in member_ids if settle_member(member_id, version, monday, now=now))


def verify() -> list[str]:
    """Compare the stored row counters with a fresh count from the placement tree."""
    credited = set(PairCredit.objects.values_list("member_id", flat=True))
    positions = list(BinaryPosition.objects.values_list("path", "member_id"))
    owner_by_path = {path: member_id for path, member_id in positions}
    expected = row_counts([path for path, member_id in positions if member_id in credited], owner_by_path)
    stored = {(c.member_id, c.row): [c.left, c.right] for c in PairCounter.objects.all().iterator()}
    problems = []
    for key in sorted(set(expected) | {k for k, v in stored.items() if v != [0, 0]}):
        if expected.get(key, [0, 0]) != stored.get(key, [0, 0]):
            problems.append(
                f"Pair counter of member {key[0]}, row {key[1]}: stored {stored.get(key)}, tree says {expected.get(key)}"
            )
    return problems


def pair_move_guard(member_ids: list[int]) -> str | None:
    """
    Refuse a placement correction that would undo pairs already paid.

    Unpaid pairs are simply recounted after the move; a paid pair cannot be taken back from a
    wallet by moving someone, so a branch counted in a row that has been paid stays where it is.
    """
    placed = list(
        BinaryPosition.objects.filter(member_id__in=member_ids).order_by("depth").values_list("path", "depth", "member_id")
    )
    if not placed:
        return None
    counted = set(PairCredit.objects.filter(member_id__in=member_ids).values_list("member_id", flat=True))
    counted_depths = {depth for _, depth, member_id in placed if member_id in counted}
    if not counted_depths:
        return None
    top_path, top_depth, _ = placed[0]
    upline = BinaryPosition.objects.filter(
        path__in=[top_path[:length] for length in range(top_depth - 1, -1, -1)]
    ).values_list("member_id", "depth")
    for owner_id, owner_depth in upline:
        rows = {depth - owner_depth for depth in counted_depths}
        if PairCompletion.objects.filter(member_id=owner_id, row__in=rows, status=PairStatus.SETTLED).exists():
            return "Pairs above this branch have already been paid, so it cannot be moved."
    return None


def _recount_member(member: Member) -> None:
    position = BinaryPosition.objects.filter(member=member).first()
    if position is None:
        return
    # Lock the counters first: an activation that is committing right now must be visible to the
    # recount below, and one that arrives later waits for this one to finish.
    counters = {c.row: c for c in PairCounter.objects.select_for_update().filter(member=member).order_by("pk")}
    fresh: dict[int, list[int]] = {}
    below = BinaryPosition.objects.filter(
        path__startswith=position.path, member__pair_credit__isnull=False
    ).exclude(pk=position.pk)
    for path, depth in below.values_list("path", "depth"):
        counts = fresh.setdefault(depth - position.depth, [0, 0])
        counts[0 if path[position.depth] == "L" else 1] += 1

    latest = below.order_by("-id").first()  # new pairs are credited to the newest counted person below
    now = timezone.now()
    version = _payable_version(now)
    for row in sorted(set(fresh) | set(counters)):
        left, right = fresh.get(row, (0, 0))
        counter = counters.get(row) or PairCounter(member=member, row=row)
        counted_before = counter.pairs  # pairs counted before a plan paid pairs have no completion and stay unpaid
        counter.left, counter.right = left, right
        counter.save()
        wanted = counter.pairs
        known = {pair.pair_number: pair for pair in PairCompletion.objects.filter(member=member, row=row)}
        # Pairs that no longer exist were never paid: the guard keeps a paid row where it is.
        PairCompletion.objects.filter(
            member=member, row=row, pair_number__gt=wanted, status__in=[PairStatus.OPEN, PairStatus.NOT_PAID]
        ).delete()
        PairCompletion.objects.bulk_create(
            [
                PairCompletion(
                    member=member,
                    row=row,
                    pair_number=number,
                    trigger_member_id=latest.member_id,
                    version=version,
                    rate_paise=version.pair_rate_paise if version else 0,
                    status=PairStatus.OPEN if version else PairStatus.NOT_PAID,
                    completed_at=now,
                )
                for number in range(counted_before + 1, wanted + 1)
                if number not in known
            ]
        )


@transaction.atomic
def recount(member_ids: list[int]) -> None:
    """Rebuild the row counters of these members from the placement tree, after a placement correction."""
    for member in Member.objects.select_for_update().filter(pk__in=member_ids).order_by("pk"):
        _recount_member(member)
