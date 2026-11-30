"""Durable outbox: work recorded in the same transaction as the change that requires it."""

from django.db import models
from django.utils import timezone


class OutboxStatus(models.TextChoices):
    PENDING = "pending", "Pending"
    FAILED = "failed", "Failed, will retry"
    DONE = "done", "Done"
    DEAD = "dead", "Dead letter"


class OutboxEvent(models.Model):
    event_type = models.CharField(max_length=80, db_index=True)
    handler = models.CharField(max_length=120)
    dedupe_key = models.CharField(max_length=160)
    payload = models.JSONField(default=dict)
    status = models.CharField(max_length=10, choices=OutboxStatus.choices, default=OutboxStatus.PENDING)
    attempts = models.PositiveSmallIntegerField(default=0)
    next_attempt_at = models.DateTimeField(default=timezone.now)
    last_error = models.TextField(blank=True)
    request_id = models.CharField(max_length=64, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    processed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["handler", "dedupe_key"], name="outbox_handler_dedupe_uniq")
        ]
        indexes = [
            models.Index(
                fields=["next_attempt_at"],
                condition=models.Q(status__in=["pending", "failed"]),
                name="outbox_due_idx",
            )
        ]
        ordering = ["id"]

    def __str__(self) -> str:
        return f"{self.event_type} [{self.status}] {self.dedupe_key}"
