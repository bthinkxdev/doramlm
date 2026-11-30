from django.conf import settings
from django.db import models

from core.models import TimeStampedModel


class TicketStatus(models.TextChoices):
    OPEN = "open", "Awaiting our reply"
    ANSWERED = "answered", "Awaiting your reply"
    RESOLVED = "resolved", "Resolved"


class TicketCategory(models.TextChoices):
    ORDER = "order", "Order or delivery"
    PAYMENT = "payment", "Payment or refund"
    WALLET = "wallet", "Wallet or withdrawal"
    NETWORK = "network", "Membership or network"
    GRIEVANCE = "grievance", "Formal grievance"
    OTHER = "other", "Something else"


class SupportTicket(TimeStampedModel):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="support_tickets")
    subject = models.CharField(max_length=150)
    category = models.CharField(max_length=10, choices=TicketCategory.choices)
    status = models.CharField(max_length=10, choices=TicketStatus.choices, default=TicketStatus.OPEN, db_index=True)
    order = models.ForeignKey("orders.Order", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["-updated_at"]

    @property
    def number(self) -> str:
        return f"T{self.pk:06d}"


class TicketMessage(models.Model):
    ticket = models.ForeignKey(SupportTicket, on_delete=models.CASCADE, related_name="messages")
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    from_staff = models.BooleanField(default=False)
    body = models.TextField(max_length=4000)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["id"]
