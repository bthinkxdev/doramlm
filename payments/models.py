"""Data layer for the payments app — models only, no business logic."""

from __future__ import annotations

from django.conf import settings
from django.db import models

from core.models import TimeStampedModel


class PaymentStatus(models.TextChoices):
    """Payment transaction lifecycle."""

    PENDING = "pending", "Pending"
    AUTHORIZED = "authorized", "Authorized"
    SUCCESS = "success", "Success"
    FAILED = "failed", "Failed"
    CANCELLED = "cancelled", "Cancelled"
    REFUNDED = "refunded", "Refunded"


class PaymentTransaction(TimeStampedModel):
    """Record of a payment attempt for an order."""

    order = models.ForeignKey(
        "orders.Order",
        on_delete=models.CASCADE,
        related_name="payment_transactions",
        verbose_name="Order",
    )
    gateway_key = models.CharField(max_length=40, db_index=True, verbose_name="Gateway key")
    amount = models.DecimalField(max_digits=12, decimal_places=2, verbose_name="Amount")
    currency = models.ForeignKey(
        "core.Currency",
        on_delete=models.PROTECT,
        related_name="payment_transactions",
        verbose_name="Currency",
    )
    status = models.CharField(
        max_length=20,
        choices=PaymentStatus.choices,
        default=PaymentStatus.PENDING,
        db_index=True,
        verbose_name="Status",
    )
    external_intent_id = models.CharField(
        max_length=120,
        blank=True,
        db_index=True,
        verbose_name="External intent ID",
    )
    external_transaction_id = models.CharField(
        max_length=120,
        blank=True,
        verbose_name="External transaction ID",
    )
    metadata = models.JSONField(default=dict, verbose_name="Metadata")

    class Meta:
        verbose_name = "Payment transaction"
        verbose_name_plural = "Payment transactions"
        indexes = [
            models.Index(fields=["order", "status"], name="pay_tx_order_status_idx"),
            models.Index(fields=["gateway_key", "status"], name="pay_tx_gateway_status_idx"),
        ]
        constraints = [
            # One provider payment can confirm at most one transaction.
            models.UniqueConstraint(
                fields=["external_transaction_id"],
                condition=models.Q(status="success") & ~models.Q(external_transaction_id=""),
                name="pay_tx_provider_payment_once",
            )
        ]

    def __str__(self) -> str:
        return f"{self.gateway_key} {self.amount} ({self.status})"


class RazorpayWebhookEventStatus(models.TextChoices):
    """
    Terminal outcome of the first time an event_id was processed.

    Deliberately has no "duplicate" member: a redelivery is a runtime fact
    (get_or_create's ``created`` flag), not something that should overwrite the
    original outcome recorded here.
    """

    PROCESSED = "processed", "Processed"
    UNKNOWN_TRANSACTION = "unknown_transaction", "Unknown transaction"
    AMOUNT_MISMATCH = "amount_mismatch", "Amount mismatch"
    CURRENCY_MISMATCH = "currency_mismatch", "Currency mismatch"
    PAYMENT_ID_MISMATCH = "payment_id_mismatch", "Payment ID mismatch"
    IGNORED_EVENT_TYPE = "ignored_event_type", "Ignored event type"
    ERROR = "error", "Error"


class RazorpayWebhookEvent(TimeStampedModel):
    """
    Durable, DB-backed dedup + audit record for one Razorpay webhook delivery.

    ``event_id`` (from the ``X-Razorpay-Event-Id`` header) is unique per event —
    this is the permanent idempotency gate for webhook retries, independent of
    the PaymentTransaction-level status guard in payments.services which handles
    the separate case of two *different* event_ids (e.g. payment.captured and
    order.paid) referring to the same payment.
    """

    event_id = models.CharField(max_length=80, unique=True, db_index=True, verbose_name="Razorpay event ID")
    event_type = models.CharField(max_length=60, db_index=True, verbose_name="Event type")
    razorpay_order_id = models.CharField(max_length=120, blank=True, db_index=True, verbose_name="Razorpay order ID")
    razorpay_payment_id = models.CharField(max_length=120, blank=True, verbose_name="Razorpay payment ID")
    payload = models.JSONField(default=dict, verbose_name="Payload")
    payment_transaction = models.ForeignKey(
        PaymentTransaction,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="razorpay_webhook_events",
        verbose_name="Payment transaction",
    )
    status = models.CharField(
        max_length=24,
        choices=RazorpayWebhookEventStatus.choices,
        db_index=True,
        verbose_name="Status",
    )

    class Meta:
        verbose_name = "Razorpay webhook event"
        verbose_name_plural = "Razorpay webhook events"

    def __str__(self) -> str:
        return f"{self.event_type} {self.event_id} ({self.status})"


class RefundStatus(models.TextChoices):
    REQUESTED = "requested", "Requested"
    INITIATED = "initiated", "Initiated with provider"
    PROCESSED = "processed", "Refunded"
    FAILED = "failed", "Failed"


class RefundMethod(models.TextChoices):
    RAZORPAY = "razorpay", "Razorpay"
    MANUAL = "manual", "Bank / UPI / cash"


class Refund(TimeStampedModel):
    """Money returned to a customer. Requesting and completing are different states."""

    order = models.ForeignKey("orders.Order", on_delete=models.PROTECT, related_name="refunds")
    payment_transaction = models.ForeignKey(
        PaymentTransaction, null=True, blank=True, on_delete=models.PROTECT, related_name="refunds"
    )
    reference = models.CharField(max_length=32, unique=True)
    idempotency_key = models.CharField(max_length=80, unique=True)
    amount_paise = models.BigIntegerField()
    method = models.CharField(max_length=10, choices=RefundMethod.choices)
    status = models.CharField(
        max_length=10, choices=RefundStatus.choices, default=RefundStatus.REQUESTED, db_index=True
    )
    provider_refund_id = models.CharField(max_length=80, null=True, blank=True, unique=True)
    manual_reference = models.CharField(max_length=80, blank=True)
    reason = models.CharField(max_length=300)
    restock = models.BooleanField(default=False)
    affects_order = models.BooleanField(
        default=True, help_text="False when returning a duplicate payment."
    )
    last_error = models.CharField(max_length=300, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    processed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-id"]
        constraints = [
            models.CheckConstraint(condition=models.Q(amount_paise__gt=0), name="refund_amount_positive")
        ]

    def __str__(self) -> str:
        return f"{self.reference} ({self.get_status_display()})"


class RefundLine(models.Model):
    """The items a refund is for, when it is item-based."""

    refund = models.ForeignKey(Refund, on_delete=models.CASCADE, related_name="lines")
    order_item = models.ForeignKey("orders.OrderItem", on_delete=models.PROTECT, related_name="refund_lines")
    quantity = models.PositiveIntegerField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["refund", "order_item"], name="refund_line_uniq"),
            models.CheckConstraint(condition=models.Q(quantity__gt=0), name="refund_line_positive"),
        ]
