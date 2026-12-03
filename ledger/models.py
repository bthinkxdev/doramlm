"""
Double-entry cash ledger in integer paise.

Entries and lines are append-only and every entry must balance; both rules are enforced by
PostgreSQL triggers (see the migrations). ``LedgerAccount.balance_paise`` is a projection that
is updated under a row lock in the same transaction and can be rebuilt from the lines.
"""

import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q


class AccountKind(models.TextChoices):
    MEMBER_PENDING = "member_pending", "Pending earnings"
    MEMBER_AVAILABLE = "member_available", "Available cash"
    MEMBER_RESERVED = "member_reserved", "Reserved for withdrawal"
    MEMBER_RECOVERABLE = "member_recoverable", "Recoverable from member"
    COMMISSION_EXPENSE = "commission_expense", "Commission expense"
    REWARD_EXPENSE = "reward_expense", "Row reward expense"
    ADJUSTMENT = "adjustment", "Manual adjustments"
    BANK = "bank", "Bank settlement clearing"
    FEE_REVENUE = "fee_revenue", "Withdrawal fee income"
    TAX_PAYABLE = "tax_payable", "Tax withheld, payable"


MEMBER_KINDS = (
    AccountKind.MEMBER_PENDING,
    AccountKind.MEMBER_AVAILABLE,
    AccountKind.MEMBER_RESERVED,
    AccountKind.MEMBER_RECOVERABLE,
)
CREDIT_NORMAL_KINDS = frozenset(
    {
        AccountKind.MEMBER_PENDING,
        AccountKind.MEMBER_AVAILABLE,
        AccountKind.MEMBER_RESERVED,
        AccountKind.FEE_REVENUE,
        AccountKind.TAX_PAYABLE,
    }
)


class Direction(models.TextChoices):
    DEBIT = "D", "Debit"
    CREDIT = "C", "Credit"


class EntryType(models.TextChoices):
    REFERRAL_COMMISSION = "referral_commission", "Referral commission"
    BINARY_COMMISSION = "binary_commission", "Binary commission"
    ROW_REWARD = "row_reward", "Row reward"
    JOINING_BONUS = "joining_bonus", "Joining bonus"
    PAIR_COMMISSION = "pair_commission", "Pair income"
    RELEASE = "release", "Pending earnings released"
    REVERSAL = "reversal", "Earning reversed"
    PAYOUT_RESERVE = "payout_reserve", "Withdrawal reserved"
    PAYOUT_RELEASE = "payout_release", "Withdrawal reservation released"
    PAYOUT_SETTLEMENT = "payout_settlement", "Withdrawal paid"
    ADJUSTMENT = "adjustment", "Manual adjustment"


EARNING_TYPES = (
    EntryType.REFERRAL_COMMISSION,
    EntryType.BINARY_COMMISSION,
    EntryType.ROW_REWARD,
    EntryType.JOINING_BONUS,
    EntryType.PAIR_COMMISSION,
)


class LedgerAccount(models.Model):
    code = models.CharField(max_length=64, unique=True)
    kind = models.CharField(max_length=24, choices=AccountKind.choices, db_index=True)
    member = models.ForeignKey(
        "members.Member", null=True, blank=True, on_delete=models.PROTECT, related_name="ledger_accounts"
    )
    balance_paise = models.BigIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["member", "kind"], condition=Q(member__isnull=False), name="ledger_member_kind_uniq"
            ),
            # Member wallets can never be overdrawn, whatever the application does.
            models.CheckConstraint(
                condition=Q(member__isnull=True) | Q(balance_paise__gte=0), name="ledger_member_non_negative"
            ),
        ]

    def __str__(self) -> str:
        return self.code


class JournalEntry(models.Model):
    uid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    entry_type = models.CharField(max_length=24, choices=EntryType.choices, db_index=True)
    idempotency_key = models.CharField(max_length=160, unique=True)
    member = models.ForeignKey(
        "members.Member", null=True, blank=True, on_delete=models.PROTECT, related_name="journal_entries"
    )
    amount_paise = models.BigIntegerField()
    source_type = models.CharField(max_length=40, blank=True)
    source_id = models.CharField(max_length=64, blank=True)
    plan_version = models.ForeignKey(
        "compensation.PlanVersion", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    reverses = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT, related_name="reversals")
    description = models.CharField(max_length=255)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.DO_NOTHING,
        db_constraint=False,
        related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-id"]
        indexes = [
            models.Index(fields=["member", "-id"], name="journal_member_idx"),
            models.Index(fields=["source_type", "source_id"], name="journal_source_idx"),
        ]
        constraints = [models.CheckConstraint(condition=Q(amount_paise__gt=0), name="journal_amount_positive")]

    def __str__(self) -> str:
        return f"{self.entry_type} {self.amount_paise}p {self.uid}"


class JournalLine(models.Model):
    entry = models.ForeignKey(JournalEntry, on_delete=models.PROTECT, related_name="lines")
    account = models.ForeignKey(LedgerAccount, on_delete=models.PROTECT, related_name="lines")
    direction = models.CharField(max_length=1, choices=Direction.choices)
    amount_paise = models.BigIntegerField()
    balance_after_paise = models.BigIntegerField()

    class Meta:
        ordering = ["id"]
        indexes = [models.Index(fields=["account", "-id"], name="journal_line_account_idx")]
        constraints = [
            models.CheckConstraint(condition=Q(amount_paise__gt=0), name="journal_line_positive"),
            models.CheckConstraint(condition=Q(direction__in=["D", "C"]), name="journal_line_direction"),
        ]


class AdjustmentStatus(models.TextChoices):
    REQUESTED = "requested", "Awaiting approval"
    APPLIED = "applied", "Applied"
    REJECTED = "rejected", "Rejected"


class WalletAdjustment(models.Model):
    """A manual cash or token correction: who asked, who approved, why, and what it posted."""

    member = models.ForeignKey("members.Member", on_delete=models.PROTECT, related_name="adjustments")
    wallet = models.CharField(max_length=6, choices=[("cash", "Cash"), ("token", "Token")])
    amount = models.BigIntegerField(help_text="Signed. Paise for cash, tokens for the token wallet.")
    reason = models.CharField(max_length=300)
    status = models.CharField(max_length=10, choices=AdjustmentStatus.choices, default=AdjustmentStatus.REQUESTED)
    idempotency_key = models.CharField(max_length=64, unique=True)
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    decided_at = models.DateTimeField(null=True, blank=True)
    journal_entry = models.OneToOneField(JournalEntry, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    token_entry = models.OneToOneField(
        "tokens.TokenEntry", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-id"]
        constraints = [models.CheckConstraint(condition=~Q(amount=0), name="adjustment_non_zero")]
