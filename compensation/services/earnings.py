"""Creation, release and reversal of cash earnings. Used by every commission type."""

from __future__ import annotations

from datetime import datetime, timedelta

from django.db import transaction
from django.utils import timezone

from compensation.models import (
    Commission,
    CommissionKind,
    CommissionReversal,
    CommissionStatus,
    PlanVersion,
    ReferralSettlement,
)
from events.services import publish
from ledger import services as ledger
from ledger.models import AccountKind, EntryType

_ENTRY_TYPE = {
    CommissionKind.REFERRAL: EntryType.REFERRAL_COMMISSION,
    CommissionKind.BINARY: EntryType.BINARY_COMMISSION,
    CommissionKind.ROW: EntryType.ROW_REWARD,
    CommissionKind.JOINING: EntryType.JOINING_BONUS,
    CommissionKind.PAIR: EntryType.PAIR_COMMISSION,
}


def _expense_kind(kind: str) -> str:
    return AccountKind.REWARD_EXPENSE if kind == CommissionKind.ROW else AccountKind.COMMISSION_EXPENSE


def first_of_next_month(now: datetime) -> datetime:
    """Midnight, local time, that starts the month after ``now``."""
    local = timezone.localtime(now)
    year, month = (local.year + 1, 1) if local.month == 12 else (local.year, local.month + 1)
    return timezone.make_aware(datetime(year, month, 1))


def referral_available_at(version: PlanVersion, now: datetime) -> datetime:
    """A monthly plan pays on the 1st of the next month, exactly; otherwise the holding days apply."""
    if version.referral_settlement == ReferralSettlement.MONTHLY:
        return first_of_next_month(now)
    return now + timedelta(days=version.commission_holding_days)


@transaction.atomic
def create_earning(
    *, kind, beneficiary, version, amount_paise, key, description, source, available_at=None, **fields
) -> Commission:
    """
    Book the ledger credit and the calculation record together.

    ``available_at`` is when the earning may reach the available balance; without it the plan's
    holding days apply.
    """
    entry = ledger.credit_pending(
        beneficiary,
        amount_paise,
        entry_type=_ENTRY_TYPE[kind],
        expense_kind=_expense_kind(kind),
        key=key,
        description=description,
        source=source,
        plan_version=version,
    )
    commission = Commission.objects.create(
        kind=kind,
        beneficiary=beneficiary,
        version=version,
        amount_paise=amount_paise,
        available_at=available_at or timezone.now() + timedelta(days=version.commission_holding_days),
        journal_entry=entry,
        **fields,
    )
    publish(
        "commission.credited",
        {"commission_id": commission.pk},
        dedupe_key=f"commission:{commission.pk}",
    )
    return commission


@transaction.atomic
def release_one(commission_id: int, *, now=None) -> bool:
    commission = (
        Commission.objects.select_for_update(of=("self",)).select_related("beneficiary").get(pk=commission_id)
    )
    now = now or timezone.now()
    if commission.status != CommissionStatus.PENDING or commission.available_at > now:
        return False
    if commission.beneficiary.status != "active":
        return False  # held, not lost, while the account is suspended
    remaining = commission.amount_paise - commission.reversed_paise
    if remaining > 0:
        ledger.release_pending(
            commission.beneficiary,
            remaining,
            key=f"release:{commission.pk}",
            description=f"Released earning #{commission.pk}",
            source=commission,
        )
    commission.status = CommissionStatus.RELEASED
    commission.released_at = now
    commission.save(update_fields=["status", "released_at", "updated_at"])
    return True


def release_due(*, now=None, limit: int = 1000) -> int:
    now = now or timezone.now()
    due = list(
        Commission.objects.filter(status=CommissionStatus.PENDING, available_at__lte=now)
        .order_by("available_at")
        .values_list("pk", flat=True)[:limit]
    )
    return sum(1 for pk in due if release_one(pk, now=now))


@transaction.atomic
def reverse_to(commission_id: int, target_paise: int, *, reference: str, description: str) -> int:
    """
    Bring the total reversed on a commission up to ``target_paise``.

    Cumulative targets plus the unique (commission, reference) pair make retries harmless.
    Returns the amount reversed by this call.
    """
    commission = (
        Commission.objects.select_for_update(of=("self",)).select_related("beneficiary").get(pk=commission_id)
    )
    if CommissionReversal.objects.filter(commission=commission, reference=reference).exists():
        return 0
    amount = min(target_paise, commission.amount_paise) - commission.reversed_paise
    if amount <= 0:
        return 0
    entry = ledger.reverse_earning(
        commission.beneficiary,
        amount,
        released=commission.status != CommissionStatus.PENDING and commission.released_at is not None,
        expense_kind=_expense_kind(commission.kind),
        key=f"reverse:{commission.pk}:{reference}",
        description=description,
        source=commission,
        plan_version=commission.version,
        reverses=commission.journal_entry,
    )
    CommissionReversal.objects.create(
        commission=commission, reference=reference, amount_paise=amount, journal_entry=entry
    )
    commission.reversed_paise += amount
    if commission.reversed_paise == commission.amount_paise:
        commission.status = CommissionStatus.REVERSED
    commission.save(update_fields=["reversed_paise", "status", "updated_at"])
    return amount
