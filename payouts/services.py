"""Bank beneficiaries and the withdrawal state machine."""

from __future__ import annotations

import hashlib
import re
import secrets
from dataclasses import dataclass
from datetime import date

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from audit import services as audit
from core.crypto import encrypt
from core.exceptions import BusinessError
from core.money import apply_bps, format_inr
from core.uploads import private_storage, save_private
from events.services import publish
from ledger import services as ledger
from members.models import KycStatus, Member, MemberStatus
from payouts.models import (
    OPEN_STATUSES,
    BankAccount,
    BankAccountStatus,
    PayoutEvent,
    PayoutRequest,
    PayoutSettings,
    PayoutSettlement,
    PayoutStatus,
    SettlementMethod,
)

_IFSC = re.compile(r"^[A-Z]{4}0[A-Z0-9]{6}$")
_ACCOUNT = re.compile(r"^\d{6,18}$")
S = PayoutStatus

# action -> (allowed current states, resulting state, note required)
ACTIONS: dict[str, tuple[tuple[str, ...], str, bool]] = {
    "review": ((S.REQUESTED, S.ON_HOLD), S.UNDER_REVIEW, False),
    "approve": ((S.UNDER_REVIEW,), S.APPROVED, False),
    "process": ((S.APPROVED,), S.PROCESSING, False),
    "hold": ((S.REQUESTED, S.UNDER_REVIEW, S.APPROVED), S.ON_HOLD, True),
    "bank_failed": ((S.PROCESSING,), S.APPROVED, True),
    "reject": ((S.REQUESTED, S.UNDER_REVIEW, S.ON_HOLD, S.APPROVED, S.PROCESSING), S.REJECTED, True),
}


def get_settings() -> PayoutSettings:
    config, _ = PayoutSettings.objects.get_or_create(pk=1)
    return config


@dataclass(frozen=True)
class Quote:
    amount: int
    fee: int
    tax: int
    net: int


def quote(amount_paise: int, config: PayoutSettings | None = None) -> Quote:
    config = config or get_settings()
    fee = config.fee_flat_paise + apply_bps(amount_paise, config.fee_bps)
    tax = apply_bps(amount_paise, config.tax_bps)
    return Quote(amount_paise, fee, tax, amount_paise - fee - tax)


def eligibility_problems(member: Member, config: PayoutSettings | None = None) -> list[str]:
    config = config or get_settings()
    problems = []
    if not config.enabled:
        problems.append("Withdrawals are not open yet.")
    if member.status != MemberStatus.ACTIVE:
        problems.append("Your account is not in good standing.")
    if config.require_verified_email and not member.email_verified_at:
        problems.append("Verify your email address.")
    if config.require_kyc and member.kyc_status != KycStatus.VERIFIED:
        problems.append("Complete identity verification.")
    return problems


# --- bank beneficiaries ------------------------------------------------------------------------
@transaction.atomic
def add_bank_account(member: Member, *, holder_name: str, bank_name: str, account_number: str, ifsc: str, request=None) -> BankAccount:
    number = re.sub(r"\s", "", account_number)
    code = ifsc.strip().upper()
    if not _ACCOUNT.match(number):
        raise BusinessError("Enter a valid account number (6 to 18 digits).", code="invalid_account")
    if not _IFSC.match(code):
        raise BusinessError("Enter a valid 11-character IFSC code.", code="invalid_ifsc")
    if len(holder_name.strip()) < 2 or len(bank_name.strip()) < 2:
        raise BusinessError("Enter the account holder and bank names.")
    Member.objects.select_for_update().get(pk=member.pk)
    if member.bank_accounts.filter(status__in=["pending", "approved"]).count() >= 3:
        raise BusinessError("Remove an existing account before adding another.")
    fingerprint = hashlib.sha256(f"{settings.SECRET_KEY}:{code}:{number}".encode()).hexdigest()
    try:
        with transaction.atomic():
            account = BankAccount.objects.create(
                member=member,
                holder_name=holder_name.strip(),
                bank_name=bank_name.strip(),
                ifsc=code,
                account_encrypted=encrypt(number),
                account_last4=number[-4:],
                fingerprint=fingerprint,
            )
    except IntegrityError as exc:
        raise BusinessError("This bank account is already saved.", code="duplicate_account") from exc
    audit.record(action="bank_account.added", actor=member.user, entity=account, request=request)
    publish("security.bank_account_added", {"member_id": member.pk}, dedupe_key=f"bank:{account.pk}")
    return account


@transaction.atomic
def review_bank_account(account: BankAccount, *, approve: bool, actor, reason: str = "", request=None) -> BankAccount:
    locked = BankAccount.objects.select_for_update(of=("self",)).select_related("member").get(pk=account.pk)
    if locked.status != BankAccountStatus.PENDING:
        raise BusinessError("This account has already been reviewed.", code="already_reviewed")
    if locked.member.user_id == actor.pk:
        raise BusinessError("You cannot verify your own bank account.")
    if not approve and not reason.strip():
        raise BusinessError("Give a reason for rejection.", code="reason_required")
    locked.status = BankAccountStatus.APPROVED if approve else BankAccountStatus.REJECTED
    locked.reviewed_by = actor
    locked.reviewed_at = timezone.now()
    locked.rejection_reason = "" if approve else reason.strip()
    locked.save()
    audit.record(
        action="bank_account.approved" if approve else "bank_account.rejected",
        actor=actor,
        entity=locked,
        reason=reason,
        request=request,
    )
    return locked


@transaction.atomic
def remove_bank_account(member: Member, account_id: int, *, request=None) -> None:
    account = BankAccount.objects.select_for_update().filter(pk=account_id, member=member).first()
    if account is None:
        raise BusinessError("Bank account not found.", code="not_found")
    if account.payouts.filter(status__in=OPEN_STATUSES).exists():
        raise BusinessError("This account has a withdrawal in progress.")
    account.status = BankAccountStatus.REMOVED
    account.save(update_fields=["status", "updated_at"])
    audit.record(action="bank_account.removed", actor=member.user, entity=account, request=request)


# --- requests ------------------------------------------------------------------------------------
def _event(payout, old: str, new: str, *, actor, note: str = "", internal: bool = False) -> None:
    PayoutEvent.objects.create(
        payout=payout, from_status=old, to_status=new, actor=actor, note=note[:500], internal=internal
    )
    if not internal:
        publish(
            "payout.status_changed",
            {"payout_id": payout.pk, "status": new},
            dedupe_key=f"payout:{payout.pk}:{new}:{timezone.now().timestamp()}",
        )


@transaction.atomic
def request_payout(member: Member, *, amount_paise: int, bank_account_id: int, idempotency_key: str, request=None) -> PayoutRequest:
    """Create the request and reserve the money in one transaction."""
    if not idempotency_key or len(idempotency_key) > 64:
        raise BusinessError("A request key is required.", code="idempotency_required")
    # Serialises all withdrawal activity of one member.
    member = Member.objects.select_for_update().get(pk=member.pk)
    existing = PayoutRequest.objects.filter(member=member, idempotency_key=idempotency_key).first()
    if existing:
        if existing.amount_paise != amount_paise:
            raise BusinessError("This request key was used for a different amount.", code="key_reused")
        return existing

    config = get_settings()
    problems = eligibility_problems(member, config)
    if problems:
        raise BusinessError(" ".join(problems), code="not_eligible")
    if not isinstance(amount_paise, int) or amount_paise <= 0:
        raise BusinessError("Enter an amount greater than zero.", code="invalid_amount")
    if amount_paise < config.min_paise:
        raise BusinessError(f"The minimum withdrawal is {format_inr(config.min_paise)}.", code="below_minimum")
    if config.max_paise and amount_paise > config.max_paise:
        raise BusinessError(f"The maximum withdrawal is {format_inr(config.max_paise)}.", code="above_maximum")
    if member.payouts.filter(status__in=OPEN_STATUSES).count() >= config.max_open_requests:
        raise BusinessError("You already have a withdrawal in progress.", code="too_many_open")
    account = BankAccount.objects.filter(pk=bank_account_id, member=member, status=BankAccountStatus.APPROVED).first()
    if account is None:
        raise BusinessError("Choose an approved bank account.", code="invalid_bank_account")
    figures = quote(amount_paise, config)
    if figures.net <= 0:
        raise BusinessError("Charges would consume the whole amount.", code="invalid_amount")

    payout = PayoutRequest.objects.create(
        reference=f"PO{timezone.localdate():%y%m%d}{secrets.token_hex(5).upper()}",
        member=member,
        bank_account=account,
        holder_name=account.holder_name,
        bank_name=account.bank_name,
        ifsc=account.ifsc,
        account_encrypted=account.account_encrypted,
        account_last4=account.account_last4,
        amount_paise=figures.amount,
        fee_paise=figures.fee,
        tax_paise=figures.tax,
        net_paise=figures.net,
        idempotency_key=idempotency_key,
    )
    payout.reservation_entry = ledger.reserve_for_payout(
        member,
        amount_paise,
        key=f"payout:{payout.pk}:reserve",
        description=f"Withdrawal {payout.reference}",
        source=payout,
        actor=member.user,
    )
    payout.save(update_fields=["reservation_entry", "updated_at"])
    _event(payout, "", S.REQUESTED, actor=member.user)
    audit.record(
        action="payout.requested",
        actor=member.user,
        entity=payout,
        after={"amount_paise": amount_paise, "reference": payout.reference},
        request=request,
    )
    return payout


def _locked(payout_id: int) -> PayoutRequest:
    return PayoutRequest.objects.select_for_update(of=("self",)).select_related("member", "bank_account").get(pk=payout_id)


def _release_reservation(payout: PayoutRequest, actor) -> None:
    payout.release_entry = ledger.release_payout_reservation(
        payout.member,
        payout.amount_paise,
        key=f"payout:{payout.pk}:release",
        description=f"Withdrawal {payout.reference} returned to wallet",
        source=payout,
        actor=actor,
    )


@transaction.atomic
def cancel_by_member(payout_id: int, member: Member, *, request=None) -> PayoutRequest:
    payout = PayoutRequest.objects.filter(pk=payout_id, member=member).first()
    if payout is None:
        raise BusinessError("Withdrawal not found.", code="not_found")
    payout = _locked(payout.pk)
    if payout.status != S.REQUESTED:
        raise BusinessError("Review has started, so this request can no longer be cancelled.", code="invalid_transition")
    _release_reservation(payout, member.user)
    old, payout.status = payout.status, S.CANCELLED
    payout.save(update_fields=["status", "release_entry", "updated_at"])
    _event(payout, old, payout.status, actor=member.user)
    audit.record(action="payout.cancelled", actor=member.user, entity=payout, request=request)
    return payout


@transaction.atomic
def act(payout_id: int, action: str, *, actor, note: str = "", request=None) -> PayoutRequest:
    """One administrative step. Approval never means payment."""
    if action not in ACTIONS:
        raise BusinessError("Unknown action.")
    allowed, target, note_required = ACTIONS[action]
    payout = _locked(payout_id)
    if payout.status not in allowed:
        raise BusinessError(
            f"This withdrawal is {payout.get_status_display().lower()}; that action is not available.",
            code="invalid_transition",
        )
    if payout.member.user_id == actor.pk:
        raise BusinessError("You cannot process your own withdrawal.", code="self_processing")
    if note_required and not note.strip():
        raise BusinessError("A reason is required.", code="reason_required")
    if action in ("approve", "process"):
        if payout.member.status != MemberStatus.ACTIVE:
            raise BusinessError("The member's account is not in good standing.")
        if get_settings().require_kyc and payout.member.kyc_status != KycStatus.VERIFIED:
            raise BusinessError("The member's identity is not verified.")
        if payout.bank_account.status != BankAccountStatus.APPROVED:
            raise BusinessError("The bank account is no longer approved.")
    if action == "approve":
        payout.approved_by = actor
    if target == S.REJECTED:
        _release_reservation(payout, actor)
    old, payout.status = payout.status, target
    if note_required:
        payout.status_note = note.strip()[:300]
    else:
        payout.status_note = ""
    payout.save(update_fields=["status", "status_note", "approved_by", "release_entry", "updated_at"])
    _event(payout, old, target, actor=actor, note=note)
    audit.record(
        action=f"payout.{action}",
        actor=actor,
        entity=payout,
        before={"status": old},
        after={"status": target},
        reason=note,
        request=request,
    )
    return payout


@transaction.atomic
def add_note(payout_id: int, *, actor, note: str) -> None:
    payout = _locked(payout_id)
    if not note.strip():
        raise BusinessError("Write a note first.")
    _event(payout, payout.status, payout.status, actor=actor, note=note.strip(), internal=True)


def settle(payout_id: int, *, method: str, utr: str, settled_on: date, proof, actor, request=None) -> PayoutSettlement:
    """Mark a processing withdrawal paid, only with a bank reference and proof."""
    reference = re.sub(r"\s", "", utr or "").upper()
    if method not in SettlementMethod.values:
        raise BusinessError("Choose how the payment was made.")
    if not 6 <= len(reference) <= 40 or not reference.isalnum():
        raise BusinessError("Enter the bank UTR or reference number.", code="invalid_reference")
    if settled_on is None or settled_on > timezone.localdate():
        raise BusinessError("Enter the date the bank transferred the money.", code="invalid_date")
    try:
        path = save_private(proof, "payout_proofs")
    except ValidationError as exc:
        raise BusinessError(" ".join(exc.messages), code="invalid_document") from exc
    try:
        return _settle_record(payout_id, method, reference, settled_on, path, actor, request)
    except Exception:
        private_storage.delete(path)
        raise


@transaction.atomic
def _settle_record(payout_id, method, reference, settled_on, path, actor, request) -> PayoutSettlement:
    payout = _locked(payout_id)
    if payout.status != S.PROCESSING:
        raise BusinessError("Only a withdrawal in processing can be marked paid.", code="invalid_transition")
    if payout.member.user_id == actor.pk:
        raise BusinessError("You cannot settle your own withdrawal.", code="self_processing")
    if settings.PAYOUT_REQUIRE_SECOND_APPROVER and payout.approved_by_id == actor.pk:
        raise BusinessError("Someone other than the approver must record the settlement.", code="second_approver_required")
    try:
        with transaction.atomic():
            settlement = PayoutSettlement(
                payout=payout, method=method, utr=reference, settled_on=settled_on, recorded_by=actor
            )
            settlement.proof.name = path
            settlement.save()
    except IntegrityError as exc:
        raise BusinessError("That bank reference is already recorded.", code="duplicate_reference") from exc
    payout.settlement_entry = ledger.settle_payout(
        payout.member,
        gross=payout.amount_paise,
        fee=payout.fee_paise,
        tax=payout.tax_paise,
        key=f"payout:{payout.pk}:settle",
        description=f"Withdrawal {payout.reference} paid, ref {reference}",
        source=payout,
        actor=actor,
    )
    old, payout.status, payout.status_note = payout.status, S.PAID, ""
    payout.save(update_fields=["status", "status_note", "settlement_entry", "updated_at"])
    _event(payout, old, S.PAID, actor=actor)
    audit.record(
        action="payout.paid",
        actor=actor,
        entity=payout,
        after={"utr": reference, "method": method, "net_paise": payout.net_paise},
        request=request,
    )
    return settlement


def reconcile() -> list[str]:
    """Each withdrawal's money must be exactly where its status says it is."""
    from django.db.models import Sum

    from ledger.models import AccountKind, LedgerAccount

    problems = []
    for payout in PayoutRequest.objects.all().iterator():
        released, settled = payout.release_entry_id is not None, payout.settlement_entry_id is not None
        expected = {
            S.PAID: (False, True),
            S.REJECTED: (True, False),
            S.CANCELLED: (True, False),
        }.get(payout.status, (False, False))
        if (released, settled) != expected:
            problems.append(f"Withdrawal {payout.reference}: ledger entries do not match status {payout.status}")
    open_by_member = dict(
        PayoutRequest.objects.filter(status__in=OPEN_STATUSES)
        .values_list("member_id")
        .annotate(total=Sum("amount_paise"))
        .order_by()
    )
    for account in LedgerAccount.objects.filter(kind=AccountKind.MEMBER_RESERVED):
        if account.balance_paise != open_by_member.get(account.member_id, 0):
            problems.append(f"Member {account.member_id}: reserved balance does not match open withdrawals")
    return problems
