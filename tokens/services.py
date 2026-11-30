"""All token movements. Every method locks the account first."""

from __future__ import annotations

import uuid
from datetime import datetime

from django.db import transaction
from django.db.models import F
from django.utils import timezone

from core.exceptions import BusinessError
from tokens.models import (
    RedemptionStatus,
    TokenAccount,
    TokenEntry,
    TokenEntryType,
    TokenLot,
    TokenPolicy,
    TokenRedemption,
)


class InsufficientTokens(BusinessError):
    code = "insufficient_tokens"


def get_policy() -> TokenPolicy:
    policy, _ = TokenPolicy.objects.get_or_create(pk=1)
    return policy


def ensure_account(member) -> TokenAccount:
    account, _ = TokenAccount.objects.get_or_create(member=member)
    return account


def _lock(member) -> TokenAccount:
    ensure_account(member)
    return TokenAccount.objects.select_for_update().get(member=member)


def _require_positive(units: int) -> None:
    if not isinstance(units, int) or isinstance(units, bool) or units <= 0:
        raise BusinessError("Enter a whole number of tokens greater than zero.", code="invalid_amount")


def _write(account, entry_type, *, key, description, available=0, reserved=0, source=None, **extra) -> TokenEntry:
    account.available += available
    account.reserved += reserved
    if account.available < 0 or account.reserved < 0:
        raise InsufficientTokens("There are not enough tokens.")
    entry = TokenEntry.objects.create(
        account=account,
        entry_type=entry_type,
        available_delta=available,
        reserved_delta=reserved,
        idempotency_key=key,
        description=description[:255],
        source_type=source._meta.label_lower if source is not None else "",
        source_id=str(source.pk) if source is not None else "",
        **extra,
    )
    account.save(update_fields=["available", "reserved"])
    return entry


def _consume(account, units: int, *, preferred_lot_id: int | None = None) -> list[list[int]]:
    """Take ``units`` out of lots, earliest expiry first. Returns [[lot_id, units], ...]."""
    lots = list(
        TokenLot.objects.select_for_update()
        .filter(account=account, remaining__gt=0)
        .order_by(F("expires_at").asc(nulls_last=True), "id")
    )
    if preferred_lot_id:
        lots.sort(key=lambda lot: lot.pk != preferred_lot_id)
    taken, needed = [], units
    for lot in lots:
        if needed == 0:
            break
        amount = min(lot.remaining, needed)
        lot.remaining -= amount
        lot.save(update_fields=["remaining"])
        taken.append([lot.pk, amount])
        needed -= amount
    if needed:
        raise InsufficientTokens("There are not enough tokens.")
    return taken


@transaction.atomic
def credit(
    member,
    units: int,
    *,
    entry_type: str = TokenEntryType.PROMOTION,
    key: str,
    description: str,
    expires_at: datetime | None = None,
    source=None,
    actor=None,
) -> TokenEntry:
    _require_positive(units)
    account = _lock(member)
    existing = TokenEntry.objects.filter(idempotency_key=key).first()
    if existing:
        return existing
    entry = _write(
        account,
        entry_type,
        key=key,
        description=description,
        available=units,
        source=source,
        expires_at=expires_at,
        created_by=actor,
    )
    TokenLot.objects.create(account=account, credit=entry, remaining=units, expires_at=expires_at)
    return entry


@transaction.atomic
def debit(member, units: int, *, key: str, description: str, actor=None, source=None) -> TokenEntry:
    """Administrative deduction."""
    _require_positive(units)
    account = _lock(member)
    existing = TokenEntry.objects.filter(idempotency_key=key).first()
    if existing:
        return existing
    if account.available < units:
        raise InsufficientTokens("There are not enough available tokens.")
    _consume(account, units)
    return _write(
        account,
        TokenEntryType.ADJUSTMENT,
        key=key,
        description=description,
        available=-units,
        source=source,
        created_by=actor,
    )


@transaction.atomic
def reverse_credit(entry: TokenEntry, *, key: str, description: str) -> TokenEntry | None:
    """
    Claw back a credit. Tokens already spent cannot make a balance negative: only what is still
    available is removed, and the shortfall is recorded in the description.
    """
    account = _lock(entry.account.member)
    existing = TokenEntry.objects.filter(idempotency_key=key).first()
    if existing:
        return existing
    units = min(entry.available_delta, account.available)
    if units <= 0:
        units = 0
    else:
        _consume(account, units, preferred_lot_id=TokenLot.objects.get(credit=entry).pk)
    shortfall = entry.available_delta - units
    if shortfall:
        description = f"{description} ({shortfall} already used, not recoverable)"
    return _write(
        account, TokenEntryType.REVERSAL, key=key, description=description, available=-units, reverses=entry
    )


@transaction.atomic
def reserve_for_order(member, order, units: int, value_paise: int) -> TokenRedemption:
    _require_positive(units)
    account = _lock(member)
    existing = TokenRedemption.objects.filter(order=order).first()
    if existing and existing.status != RedemptionStatus.RELEASED:
        return existing
    if account.available < units:
        raise InsufficientTokens("You do not have that many tokens available.")
    allocations = _consume(account, units)
    _write(
        account,
        TokenEntryType.RESERVE,
        key=f"redeem:{order.pk}:reserve:{uuid.uuid4().hex}",
        description=f"Reserved for order {order.order_number}",
        available=-units,
        reserved=units,
        source=order,
    )
    redemption, _ = TokenRedemption.objects.update_or_create(
        order=order,
        defaults={
            "account": account,
            "units": units,
            "value_paise": value_paise,
            "allocations": allocations,
            "status": RedemptionStatus.RESERVED,
        },
    )
    return redemption


def _locked_redemption(order) -> tuple[TokenRedemption, TokenAccount] | None:
    found = TokenRedemption.objects.filter(order=order).select_related("account__member").first()
    if found is None:
        return None
    account = _lock(found.account.member)
    return TokenRedemption.objects.select_for_update().get(pk=found.pk), account


@transaction.atomic
def commit_redemption(order) -> TokenRedemption | None:
    locked = _locked_redemption(order)
    if locked is None:
        return None
    redemption, account = locked
    if redemption.status == RedemptionStatus.COMMITTED:
        return redemption
    if redemption.status != RedemptionStatus.RESERVED:
        raise BusinessError("The token reservation for this order was already released.", code="redemption_released")
    _write(
        account,
        TokenEntryType.REDEEM,
        key=f"redeem:{order.pk}:commit",
        description=f"Redeemed on order {order.order_number}",
        reserved=-redemption.units,
        source=order,
    )
    redemption.status = RedemptionStatus.COMMITTED
    redemption.save(update_fields=["status", "updated_at"])
    return redemption


@transaction.atomic
def release_redemption(order) -> TokenRedemption | None:
    """Return reserved tokens to their original lots. Does nothing unless still reserved."""
    locked = _locked_redemption(order)
    if locked is None:
        return None
    redemption, account = locked
    if redemption.status != RedemptionStatus.RESERVED:
        return redemption
    for lot_id, units in redemption.allocations:
        TokenLot.objects.filter(pk=lot_id).update(remaining=F("remaining") + units)
    _write(
        account,
        TokenEntryType.RELEASE,
        key=f"redeem:{order.pk}:release:{uuid.uuid4().hex}",
        description=f"Released from order {order.order_number}",
        available=redemption.units,
        reserved=-redemption.units,
        source=order,
    )
    redemption.status = RedemptionStatus.RELEASED
    redemption.save(update_fields=["status", "updated_at"])
    return redemption


@transaction.atomic
def refund_redemption(order, target_units: int, *, key: str) -> TokenEntry | None:
    """
    Bring the total returned for this order up to ``target_units`` (cumulative), so repeated
    partial refunds can never return more than was redeemed.
    """
    locked = _locked_redemption(order)
    if locked is None:
        return None
    redemption, account = locked
    if redemption.status != RedemptionStatus.COMMITTED:
        return None
    units = min(target_units, redemption.units) - redemption.refunded_units
    if units <= 0 or TokenEntry.objects.filter(idempotency_key=key).exists():
        return None
    expiries = TokenLot.objects.filter(pk__in=[a[0] for a in redemption.allocations]).values_list(
        "expires_at", flat=True
    )
    dated = [value for value in expiries if value is not None]
    expires_at = min(dated) if dated else None
    entry = _write(
        account,
        TokenEntryType.REFUND,
        key=key,
        description=f"Returned from order {order.order_number}",
        available=units,
        source=order,
        expires_at=expires_at,
    )
    TokenLot.objects.create(account=account, credit=entry, remaining=units, expires_at=expires_at)
    redemption.refunded_units += units
    redemption.save(update_fields=["refunded_units", "updated_at"])
    return entry


def expire_due(now: datetime | None = None) -> int:
    """Expire unspent lots. Safe to run repeatedly."""
    now = now or timezone.now()
    expired = 0
    due = list(
        TokenLot.objects.filter(remaining__gt=0, expires_at__lte=now).values_list("pk", "account__member_id")
    )
    from members.models import Member

    for lot_id, member_id in due:
        with transaction.atomic():
            account = _lock(Member.objects.get(pk=member_id))
            lot = TokenLot.objects.select_for_update().get(pk=lot_id)
            if lot.remaining <= 0:
                continue
            units = lot.remaining
            _write(
                account,
                TokenEntryType.EXPIRY,
                key=f"expiry:{lot.pk}:{uuid.uuid4().hex}",  # the locked lot prevents repeats
                description="Tokens expired",
                available=-units,
                reverses=lot.credit,
            )
            lot.remaining = 0
            lot.save(update_fields=["remaining"])
            expired += units
    return expired
