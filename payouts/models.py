"""Member withdrawals, reviewed and settled manually. Nothing is ever sent automatically."""

from django.conf import settings
from django.db import models
from django.db.models import F, Q

from core.models import TimeStampedModel
from core.uploads import private_storage


class BankAccountStatus(models.TextChoices):
    PENDING = "pending", "Awaiting verification"
    APPROVED = "approved", "Approved"
    REJECTED = "rejected", "Rejected"
    REMOVED = "removed", "Removed"


class BankAccount(TimeStampedModel):
    member = models.ForeignKey("members.Member", on_delete=models.PROTECT, related_name="bank_accounts")
    holder_name = models.CharField(max_length=150)
    bank_name = models.CharField(max_length=120)
    ifsc = models.CharField(max_length=11)
    account_encrypted = models.TextField()
    account_last4 = models.CharField(max_length=4)
    fingerprint = models.CharField(max_length=64, db_index=True)
    status = models.CharField(max_length=10, choices=BankAccountStatus.choices, default=BankAccountStatus.PENDING)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    rejection_reason = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["member", "fingerprint"],
                condition=Q(status__in=["pending", "approved"]),
                name="bank_account_live_uniq",
            )
        ]

    def __str__(self) -> str:
        return f"{self.bank_name} ····{self.account_last4}"


class PayoutSettings(TimeStampedModel):
    """Singleton. Withdrawals are off until an administrator configures and enables them."""

    enabled = models.BooleanField(default=False)
    min_paise = models.BigIntegerField(default=0)
    max_paise = models.BigIntegerField(default=0, help_text="0 = no maximum.")
    max_open_requests = models.PositiveSmallIntegerField(default=1)
    fee_flat_paise = models.BigIntegerField(default=0)
    fee_bps = models.PositiveIntegerField(default=0)
    tax_bps = models.PositiveIntegerField(
        default=0, help_text="Tax withheld at source. Confirm the rate with your accountant."
    )
    require_kyc = models.BooleanField(default=True)
    require_verified_email = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(fee_bps__lte=10000, tax_bps__lte=10000, min_paise__gte=0, fee_flat_paise__gte=0),
                name="payout_settings_range",
            )
        ]

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)


class PayoutStatus(models.TextChoices):
    REQUESTED = "requested", "Requested"
    UNDER_REVIEW = "under_review", "Under review"
    APPROVED = "approved", "Approved"
    PROCESSING = "processing", "Processing"
    PAID = "paid", "Paid"
    REJECTED = "rejected", "Rejected"
    ON_HOLD = "on_hold", "On hold"
    CANCELLED = "cancelled", "Cancelled"


OPEN_STATUSES = (
    PayoutStatus.REQUESTED,
    PayoutStatus.UNDER_REVIEW,
    PayoutStatus.APPROVED,
    PayoutStatus.PROCESSING,
    PayoutStatus.ON_HOLD,
)


class PayoutRequest(TimeStampedModel):
    reference = models.CharField(max_length=24, unique=True)
    member = models.ForeignKey("members.Member", on_delete=models.PROTECT, related_name="payouts")
    bank_account = models.ForeignKey(BankAccount, on_delete=models.PROTECT, related_name="payouts")
    # Copied at request time so later edits cannot redirect an approved payment.
    holder_name = models.CharField(max_length=150)
    bank_name = models.CharField(max_length=120)
    ifsc = models.CharField(max_length=11)
    account_encrypted = models.TextField()
    account_last4 = models.CharField(max_length=4)

    amount_paise = models.BigIntegerField()
    fee_paise = models.BigIntegerField(default=0)
    tax_paise = models.BigIntegerField(default=0)
    net_paise = models.BigIntegerField()
    status = models.CharField(
        max_length=14, choices=PayoutStatus.choices, default=PayoutStatus.REQUESTED, db_index=True
    )
    idempotency_key = models.CharField(max_length=64)
    status_note = models.CharField(max_length=300, blank=True, help_text="Shown to the member.")
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    reservation_entry = models.OneToOneField(
        "ledger.JournalEntry", null=True, on_delete=models.PROTECT, related_name="+"
    )
    release_entry = models.OneToOneField(
        "ledger.JournalEntry", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    settlement_entry = models.OneToOneField(
        "ledger.JournalEntry", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        ordering = ["-id"]
        constraints = [
            models.UniqueConstraint(fields=["member", "idempotency_key"], name="payout_idempotency_uniq"),
            models.CheckConstraint(
                condition=Q(amount_paise__gt=0, net_paise__gt=0, fee_paise__gte=0, tax_paise__gte=0)
                & Q(amount_paise=F("net_paise") + F("fee_paise") + F("tax_paise")),
                name="payout_amounts_consistent",
            ),
            # A request can never be both released back to the wallet and paid out.
            models.CheckConstraint(
                condition=Q(release_entry__isnull=True) | Q(settlement_entry__isnull=True),
                name="payout_release_xor_settle",
            ),
        ]

    def __str__(self) -> str:
        return self.reference


class PayoutEvent(models.Model):
    """Append-only status history and internal notes (database trigger)."""

    payout = models.ForeignKey(PayoutRequest, on_delete=models.PROTECT, related_name="events")
    from_status = models.CharField(max_length=14, blank=True)
    to_status = models.CharField(max_length=14)
    note = models.CharField(max_length=500, blank=True)
    internal = models.BooleanField(default=False)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        on_delete=models.DO_NOTHING,
        db_constraint=False,
        related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["id"]


class SettlementMethod(models.TextChoices):
    NEFT = "neft", "NEFT"
    RTGS = "rtgs", "RTGS"
    IMPS = "imps", "IMPS"
    UPI = "upi", "UPI"
    CHEQUE = "cheque", "Cheque"


class PayoutSettlement(models.Model):
    """Evidence that money left the company account."""

    payout = models.OneToOneField(PayoutRequest, on_delete=models.PROTECT, related_name="settlement")
    method = models.CharField(max_length=8, choices=SettlementMethod.choices)
    utr = models.CharField(max_length=40, unique=True, verbose_name="UTR / bank reference")
    settled_on = models.DateField()
    proof = models.FileField(storage=private_storage, upload_to="payout_proofs/", max_length=200)
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
