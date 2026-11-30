"""Wallet figures derived from the ledger, and reconciliation."""

from __future__ import annotations

from django.db.models import Case, F, Q, Sum, When
from django.db.models.functions import Coalesce

from ledger.models import (
    CREDIT_NORMAL_KINDS,
    EARNING_TYPES,
    AccountKind,
    Direction,
    EntryType,
    JournalEntry,
    JournalLine,
    LedgerAccount,
)


def _total(queryset) -> int:
    return queryset.aggregate(total=Coalesce(Sum("amount_paise"), 0))["total"]


def wallet_summary(member) -> dict[str, int]:
    balances = dict(LedgerAccount.objects.filter(member=member).values_list("kind", "balance_paise"))
    entries = JournalEntry.objects.filter(member=member)
    return {
        "pending": balances.get(AccountKind.MEMBER_PENDING, 0),
        "available": balances.get(AccountKind.MEMBER_AVAILABLE, 0),
        "reserved": balances.get(AccountKind.MEMBER_RESERVED, 0),
        "recoverable": balances.get(AccountKind.MEMBER_RECOVERABLE, 0),
        "total_earned": _total(entries.filter(entry_type__in=EARNING_TYPES)),
        "total_reversed": _total(entries.filter(entry_type=EntryType.REVERSAL)),
        "total_withdrawn": _total(entries.filter(entry_type=EntryType.PAYOUT_SETTLEMENT)),
    }


def earnings_by_type(member) -> dict[str, int]:
    rows = (
        JournalEntry.objects.filter(member=member, entry_type__in=EARNING_TYPES)
        .values("entry_type")
        .annotate(total=Sum("amount_paise"))
        .order_by()
    )
    totals = {entry_type: 0 for entry_type in EARNING_TYPES}
    totals.update({row["entry_type"]: row["total"] for row in rows})
    return totals


def statement(member):
    """Member wallet movements, newest first (one row per affected wallet account)."""
    return (
        JournalLine.objects.filter(account__member=member)
        .select_related("entry", "account")
        .order_by("-id")
    )


def liabilities() -> dict[str, int]:
    rows = dict(
        LedgerAccount.objects.filter(member__isnull=False)
        .values_list("kind")
        .annotate(total=Sum("balance_paise"))
        .order_by()
    )
    return {kind: rows.get(kind, 0) for kind in AccountKind.values if kind.startswith("member_")}


def reconcile() -> list[str]:
    """Independent proof of the ledger invariants. An empty list means everything agrees."""
    problems: list[str] = []
    unbalanced = (
        JournalLine.objects.values("entry_id")
        .annotate(
            debit=Coalesce(Sum("amount_paise", filter=Q(direction=Direction.DEBIT)), 0),
            credit=Coalesce(Sum("amount_paise", filter=Q(direction=Direction.CREDIT)), 0),
        )
        .exclude(debit=F("credit"))
        .order_by()
    )
    problems += [f"Journal entry {row['entry_id']} is unbalanced" for row in unbalanced]

    computed = dict(
        JournalLine.objects.values_list("account_id")
        .annotate(
            net_credit=Sum(
                Case(
                    When(direction=Direction.CREDIT, then=F("amount_paise")),
                    default=-F("amount_paise"),
                )
            )
        )
        .order_by()
    )
    for account in LedgerAccount.objects.all().iterator():
        net = computed.get(account.pk, 0)
        expected = net if account.kind in CREDIT_NORMAL_KINDS else -net
        if expected != account.balance_paise:
            problems.append(
                f"Account {account.code}: stored {account.balance_paise}p, ledger says {expected}p"
            )
    return problems
