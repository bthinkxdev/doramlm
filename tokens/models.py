"""
Promotional loyalty tokens: a separate unit with a separate ledger.

Tokens are not money. There is no transfer between members and no conversion to cash.
"""

from django.conf import settings
from django.db import models
from django.db.models import Q

from core.models import TimeStampedModel


class TokenPolicy(TimeStampedModel):
    """Singleton. Redemption stays off until an administrator enables it."""

    redemption_enabled = models.BooleanField(default=False)
    paise_per_token = models.PositiveIntegerField(default=0, help_text="Discount value of one token, in paise.")
    max_order_share_bps = models.PositiveIntegerField(
        default=0, help_text="Largest share of eligible items payable with tokens (100 = 1%)."
    )
    min_redemption_units = models.PositiveIntegerField(default=1)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(max_order_share_bps__lte=10000), name="token_share_max_100pct")
        ]

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)


class TokenAccount(models.Model):
    member = models.OneToOneField("members.Member", on_delete=models.PROTECT, related_name="token_account")
    available = models.BigIntegerField(default=0)
    reserved = models.BigIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(available__gte=0), name="token_available_non_negative"),
            models.CheckConstraint(condition=Q(reserved__gte=0), name="token_reserved_non_negative"),
        ]

    def __str__(self) -> str:
        return f"Tokens of member {self.member_id}"


class TokenEntryType(models.TextChoices):
    ROW_REWARD = "row_reward", "Row reward"
    PROMOTION = "promotion", "Promotional credit"
    ADJUSTMENT = "adjustment", "Manual adjustment"
    REVERSAL = "reversal", "Reversal"
    RESERVE = "reserve", "Reserved for an order"
    REDEEM = "redeem", "Redeemed"
    RELEASE = "release", "Reservation released"
    REFUND = "refund", "Returned after refund"
    EXPIRY = "expiry", "Expired"


class TokenEntry(models.Model):
    """Append-only (database trigger)."""

    account = models.ForeignKey(TokenAccount, on_delete=models.PROTECT, related_name="entries")
    entry_type = models.CharField(max_length=16, choices=TokenEntryType.choices, db_index=True)
    available_delta = models.BigIntegerField(default=0)
    reserved_delta = models.BigIntegerField(default=0)
    idempotency_key = models.CharField(max_length=160, unique=True)
    source_type = models.CharField(max_length=40, blank=True)
    source_id = models.CharField(max_length=64, blank=True)
    description = models.CharField(max_length=255)
    expires_at = models.DateTimeField(null=True, blank=True)
    reverses = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT, related_name="reversals")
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
        indexes = [models.Index(fields=["account", "-id"], name="token_entry_account_idx")]


class TokenLot(models.Model):
    """Unspent remainder of one credit, consumed earliest-expiry first."""

    account = models.ForeignKey(TokenAccount, on_delete=models.PROTECT, related_name="lots")
    credit = models.OneToOneField(TokenEntry, on_delete=models.PROTECT, related_name="lot")
    remaining = models.BigIntegerField()
    expires_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [models.CheckConstraint(condition=Q(remaining__gte=0), name="token_lot_non_negative")]
        indexes = [
            models.Index(fields=["expires_at"], name="token_lot_expiry_idx", condition=Q(remaining__gt=0))
        ]


class RedemptionStatus(models.TextChoices):
    RESERVED = "reserved", "Reserved"
    COMMITTED = "committed", "Redeemed"
    RELEASED = "released", "Released"


class TokenRedemption(TimeStampedModel):
    order = models.OneToOneField("orders.Order", on_delete=models.PROTECT, related_name="token_redemption")
    account = models.ForeignKey(TokenAccount, on_delete=models.PROTECT, related_name="redemptions")
    units = models.BigIntegerField()
    value_paise = models.BigIntegerField()
    refunded_units = models.BigIntegerField(default=0)
    status = models.CharField(max_length=10, choices=RedemptionStatus.choices, default=RedemptionStatus.RESERVED)
    allocations = models.JSONField(default=list)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(units__gt=0), name="redemption_units_positive"),
            models.CheckConstraint(
                condition=Q(refunded_units__gte=0, refunded_units__lte=models.F("units")),
                name="redemption_refund_within_units",
            ),
        ]
