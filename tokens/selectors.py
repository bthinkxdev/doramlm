from django.db.models import Q, Sum
from django.db.models.functions import Coalesce

from tokens.models import TokenAccount, TokenEntry, TokenEntryType, TokenLot

_EARNED = (TokenEntryType.ROW_REWARD, TokenEntryType.PROMOTION)


def summary(member) -> dict[str, int]:
    account = TokenAccount.objects.filter(member=member).first()
    entries = TokenEntry.objects.filter(account__member=member)
    totals = entries.aggregate(
        earned=Coalesce(Sum("available_delta", filter=Q(entry_type__in=_EARNED)), 0),
        redeemed=Coalesce(Sum("reserved_delta", filter=Q(entry_type=TokenEntryType.REDEEM)), 0),
        returned=Coalesce(Sum("available_delta", filter=Q(entry_type=TokenEntryType.REFUND)), 0),
        expired=Coalesce(Sum("available_delta", filter=Q(entry_type=TokenEntryType.EXPIRY)), 0),
    )
    return {
        "available": account.available if account else 0,
        "reserved": account.reserved if account else 0,
        "earned": totals["earned"],
        "redeemed": -totals["redeemed"] - totals["returned"],
        "expired": -totals["expired"],
    }


def statement(member):
    return TokenEntry.objects.filter(account__member=member).order_by("-id")


def liability_units() -> int:
    totals = TokenAccount.objects.aggregate(
        a=Coalesce(Sum("available"), 0), r=Coalesce(Sum("reserved"), 0)
    )
    return totals["a"] + totals["r"]


def reconcile() -> list[str]:
    problems = []
    ledger = {
        row["account_id"]: row
        for row in TokenEntry.objects.values("account_id")
        .annotate(a=Sum("available_delta"), r=Sum("reserved_delta"))
        .order_by()
    }
    lots = dict(TokenLot.objects.values_list("account_id").annotate(total=Sum("remaining")).order_by())
    for account in TokenAccount.objects.all().iterator():
        row = ledger.get(account.pk, {"a": 0, "r": 0})
        if (row["a"], row["r"]) != (account.available, account.reserved):
            problems.append(
                f"Token account {account.pk}: stored {account.available}/{account.reserved}, "
                f"ledger says {row['a']}/{row['r']}"
            )
        if lots.get(account.pk, 0) != account.available:
            problems.append(f"Token account {account.pk}: lots do not match the available balance")
    return problems
