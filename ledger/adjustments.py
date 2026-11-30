"""Audited manual wallet corrections with an optional second-person approval."""

from __future__ import annotations

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from audit import services as audit
from core.exceptions import BusinessError
from events.services import publish
from ledger import services as ledger
from ledger.models import AdjustmentStatus, WalletAdjustment
from tokens import services as tokens
from tokens.models import TokenEntryType


def needs_second_approval(wallet: str, amount: int) -> bool:
    threshold = (
        settings.ADJUSTMENT_SECOND_APPROVAL_PAISE if wallet == "cash" else settings.ADJUSTMENT_SECOND_APPROVAL_TOKENS
    )
    return bool(threshold) and abs(amount) >= threshold


@transaction.atomic
def request_adjustment(member, *, wallet: str, amount: int, reason: str, key: str, actor, request=None) -> WalletAdjustment:
    if wallet not in ("cash", "token"):
        raise BusinessError("Unknown wallet.")
    if not amount:
        raise BusinessError("Enter a non-zero amount.")
    if len(reason.strip()) < 5:
        raise BusinessError("Explain the reason for this adjustment.", code="reason_required")
    if member.user_id == actor.pk:
        raise BusinessError("You cannot adjust your own wallet.", code="self_adjustment")
    adjustment, created = WalletAdjustment.objects.get_or_create(
        idempotency_key=key,
        defaults={
            "member": member,
            "wallet": wallet,
            "amount": amount,
            "reason": reason.strip(),
            "requested_by": actor,
        },
    )
    if not created:
        if (adjustment.member_id, adjustment.wallet, adjustment.amount) != (member.pk, wallet, amount):
            raise BusinessError("This form was already submitted with different values.", code="key_reused")
        return adjustment
    audit.record(
        action="wallet.adjustment_requested",
        actor=actor,
        entity=adjustment,
        after={"member": member.member_id, "wallet": wallet, "amount": amount},
        reason=reason,
        request=request,
    )
    if not needs_second_approval(wallet, amount):
        return decide(adjustment, approve=True, actor=actor, request=request)
    return adjustment


@transaction.atomic
def decide(adjustment: WalletAdjustment, *, approve: bool, actor, request=None) -> WalletAdjustment:
    locked = WalletAdjustment.objects.select_for_update(of=("self",)).select_related("member").get(pk=adjustment.pk)
    if locked.status != AdjustmentStatus.REQUESTED:
        raise BusinessError("This adjustment has already been decided.", code="already_decided")
    if approve and needs_second_approval(locked.wallet, locked.amount) and locked.requested_by_id == actor.pk:
        raise BusinessError("A different administrator must approve this adjustment.", code="second_approver_required")
    if locked.member.user_id == actor.pk:
        raise BusinessError("You cannot approve an adjustment to your own wallet.", code="self_adjustment")
    if approve:
        key = f"adjustment:{locked.pk}"
        description = f"Adjustment: {locked.reason}"
        if locked.wallet == "cash":
            locked.journal_entry = ledger.adjust(
                locked.member, locked.amount, key=key, description=description, source=locked, actor=actor
            )
        elif locked.amount > 0:
            locked.token_entry = tokens.credit(
                locked.member,
                locked.amount,
                entry_type=TokenEntryType.ADJUSTMENT,
                key=key,
                description=description,
                source=locked,
                actor=actor,
            )
        else:
            locked.token_entry = tokens.debit(
                locked.member, -locked.amount, key=key, description=description, source=locked, actor=actor
            )
        publish("wallet.adjusted", {"adjustment_id": locked.pk}, dedupe_key=key)
    locked.status = AdjustmentStatus.APPLIED if approve else AdjustmentStatus.REJECTED
    locked.decided_by = actor
    locked.decided_at = timezone.now()
    locked.save()
    audit.record(
        action="wallet.adjustment_applied" if approve else "wallet.adjustment_rejected",
        actor=actor,
        entity=locked,
        request=request,
    )
    return locked
