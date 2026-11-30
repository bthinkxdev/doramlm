"""The only code that moves money inside the platform."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from django.db import transaction

from core.exceptions import BusinessError
from ledger.models import (
    CREDIT_NORMAL_KINDS,
    MEMBER_KINDS,
    AccountKind,
    Direction,
    EntryType,
    JournalEntry,
    JournalLine,
    LedgerAccount,
)

D, C = Direction.DEBIT, Direction.CREDIT


class InsufficientFunds(BusinessError):
    code = "insufficient_funds"


@dataclass(frozen=True)
class Line:
    account: LedgerAccount
    direction: str
    amount: int


def ensure_member_accounts(member) -> None:
    for kind in MEMBER_KINDS:
        LedgerAccount.objects.get_or_create(
            member=member, kind=kind, defaults={"code": f"member:{member.pk}:{kind}"}
        )


def member_account(member, kind: str) -> LedgerAccount:
    account, _ = LedgerAccount.objects.get_or_create(
        member=member, kind=kind, defaults={"code": f"member:{member.pk}:{kind}"}
    )
    return account


def system_account(kind: str) -> LedgerAccount:
    account, _ = LedgerAccount.objects.get_or_create(code=f"system:{kind}", defaults={"kind": kind})
    return account


@transaction.atomic
def post(
    *,
    entry_type: str,
    key: str,
    accounts: list[LedgerAccount],
    build: Callable[[dict[int, LedgerAccount]], list[Line]],
    member=None,
    description: str,
    source=None,
    plan_version=None,
    reverses: JournalEntry | None = None,
    actor=None,
) -> JournalEntry:
    """
    Post one balanced entry.

    Accounts are locked in primary-key order (no deadlocks) *before* ``build`` decides the lines,
    so decisions are made on current balances. A repeated ``key`` returns the original entry.
    """
    locked = {
        account.pk: account
        for account in LedgerAccount.objects.select_for_update()
        .filter(pk__in=[a.pk for a in accounts])
        .order_by("pk")
    }
    existing = JournalEntry.objects.filter(idempotency_key=key).first()
    if existing:
        if existing.entry_type != entry_type or existing.member_id != (member.pk if member else None):
            raise BusinessError("This reference was already used for a different transaction.", code="key_reused")
        return existing

    lines = [line for line in build(locked) if line.amount != 0]
    if any(line.amount < 0 for line in lines):
        raise BusinessError("Ledger amounts must be positive.", code="invalid_amount")
    debits = sum(line.amount for line in lines if line.direction == D)
    credits = sum(line.amount for line in lines if line.direction == C)
    if len(lines) < 2 or debits != credits or debits <= 0:
        raise BusinessError("The transaction does not balance.", code="unbalanced")

    entry = JournalEntry.objects.create(
        entry_type=entry_type,
        idempotency_key=key,
        member=member,
        amount_paise=debits,
        source_type=source._meta.label_lower if source is not None else "",
        source_id=str(source.pk) if source is not None else "",
        plan_version=plan_version,
        reverses=reverses,
        description=description[:255],
        created_by=actor,
    )
    rows = []
    for line in lines:
        account = locked[line.account.pk]
        sign = 1 if (line.direction == C) == (account.kind in CREDIT_NORMAL_KINDS) else -1
        account.balance_paise += sign * line.amount
        if account.member_id and account.balance_paise < 0:
            raise InsufficientFunds("The available balance is not enough for this transaction.")
        rows.append(
            JournalLine(
                entry=entry,
                account=account,
                direction=line.direction,
                amount_paise=line.amount,
                balance_after_paise=account.balance_paise,
            )
        )
    JournalLine.objects.bulk_create(rows)
    for account in locked.values():
        account.save(update_fields=["balance_paise"])
    return entry


def _require_positive(amount: int) -> None:
    if not isinstance(amount, int) or isinstance(amount, bool) or amount <= 0:
        raise BusinessError("Enter an amount greater than zero.", code="invalid_amount")


def credit_pending(member, amount: int, *, entry_type: str, expense_kind: str, key: str, **meta) -> JournalEntry:
    """Book an earning that is not yet withdrawable."""
    _require_positive(amount)
    expense = system_account(expense_kind)
    pending = member_account(member, AccountKind.MEMBER_PENDING)
    return post(
        entry_type=entry_type,
        key=key,
        member=member,
        accounts=[expense, pending],
        build=lambda _: [Line(expense, D, amount), Line(pending, C, amount)],
        **meta,
    )


def release_pending(member, amount: int, *, key: str, **meta) -> JournalEntry:
    """Move an earning to available, first netting anything the member owes back."""
    _require_positive(amount)
    pending = member_account(member, AccountKind.MEMBER_PENDING)
    available = member_account(member, AccountKind.MEMBER_AVAILABLE)
    recoverable = member_account(member, AccountKind.MEMBER_RECOVERABLE)

    def build(locked):
        offset = min(locked[recoverable.pk].balance_paise, amount)
        return [Line(pending, D, amount), Line(recoverable, C, offset), Line(available, C, amount - offset)]

    return post(
        entry_type=EntryType.RELEASE,
        key=key,
        member=member,
        accounts=[pending, available, recoverable],
        build=build,
        **meta,
    )


def reverse_earning(member, amount: int, *, released: bool, expense_kind: str, key: str, **meta) -> JournalEntry:
    """
    Compensating entry for an earning.

    Money already withdrawn cannot be taken from the wallet; the shortfall is booked as
    recoverable and netted against future releases.
    """
    _require_positive(amount)
    expense = system_account(expense_kind)
    pending = member_account(member, AccountKind.MEMBER_PENDING)
    available = member_account(member, AccountKind.MEMBER_AVAILABLE)
    recoverable = member_account(member, AccountKind.MEMBER_RECOVERABLE)

    def build(locked):
        if not released:
            return [Line(pending, D, amount), Line(expense, C, amount)]
        taken = min(locked[available.pk].balance_paise, amount)
        return [Line(available, D, taken), Line(recoverable, D, amount - taken), Line(expense, C, amount)]

    return post(
        entry_type=EntryType.REVERSAL,
        key=key,
        member=member,
        accounts=[expense, pending, available, recoverable],
        build=build,
        **meta,
    )


def _transfer(member, amount: int, *, source_kind: str, target_kind: str, entry_type: str, key: str, **meta):
    _require_positive(amount)
    source_account = member_account(member, source_kind)
    target_account = member_account(member, target_kind)
    return post(
        entry_type=entry_type,
        key=key,
        member=member,
        accounts=[source_account, target_account],
        build=lambda _: [Line(source_account, D, amount), Line(target_account, C, amount)],
        **meta,
    )


def reserve_for_payout(member, amount: int, *, key: str, **meta) -> JournalEntry:
    return _transfer(
        member,
        amount,
        source_kind=AccountKind.MEMBER_AVAILABLE,
        target_kind=AccountKind.MEMBER_RESERVED,
        entry_type=EntryType.PAYOUT_RESERVE,
        key=key,
        **meta,
    )


def release_payout_reservation(member, amount: int, *, key: str, **meta) -> JournalEntry:
    return _transfer(
        member,
        amount,
        source_kind=AccountKind.MEMBER_RESERVED,
        target_kind=AccountKind.MEMBER_AVAILABLE,
        entry_type=EntryType.PAYOUT_RELEASE,
        key=key,
        **meta,
    )


def settle_payout(member, *, gross: int, fee: int, tax: int, key: str, **meta) -> JournalEntry:
    _require_positive(gross)
    net = gross - fee - tax
    if fee < 0 or tax < 0 or net <= 0:
        raise BusinessError("Charges cannot exceed the withdrawal amount.", code="invalid_amount")
    reserved = member_account(member, AccountKind.MEMBER_RESERVED)
    bank = system_account(AccountKind.BANK)
    fees = system_account(AccountKind.FEE_REVENUE)
    taxes = system_account(AccountKind.TAX_PAYABLE)
    return post(
        entry_type=EntryType.PAYOUT_SETTLEMENT,
        key=key,
        member=member,
        accounts=[reserved, bank, fees, taxes],
        build=lambda _: [Line(reserved, D, gross), Line(bank, C, net), Line(fees, C, fee), Line(taxes, C, tax)],
        **meta,
    )


def adjust(member, signed_amount: int, *, key: str, **meta) -> JournalEntry:
    """Administrative correction of the available balance. Positive credits the member."""
    _require_positive(abs(signed_amount))
    amount = abs(signed_amount)
    adjustment = system_account(AccountKind.ADJUSTMENT)
    available = member_account(member, AccountKind.MEMBER_AVAILABLE)
    if signed_amount > 0:
        lines = [Line(adjustment, D, amount), Line(available, C, amount)]
    else:
        lines = [Line(available, D, amount), Line(adjustment, C, amount)]
    return post(
        entry_type=EntryType.ADJUSTMENT,
        key=key,
        member=member,
        accounts=[adjustment, available],
        build=lambda _: lines,
        **meta,
    )
