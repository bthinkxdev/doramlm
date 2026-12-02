"""Append-only record of privileged and security-relevant actions."""

from django.conf import settings
from django.db import models
from django.utils import timezone


class AuditLog(models.Model):
    # No database constraint and DO_NOTHING: deleting a user must never rewrite history.
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.DO_NOTHING,
        db_constraint=False,
        related_name="+",
    )
    actor_label = models.CharField(max_length=254, blank=True)
    action = models.CharField(max_length=80, db_index=True)
    entity_type = models.CharField(max_length=80, blank=True)
    entity_id = models.CharField(max_length=64, blank=True)
    before = models.JSONField(null=True, blank=True)
    after = models.JSONField(null=True, blank=True)
    reason = models.TextField(blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    request_id = models.CharField(max_length=64, blank=True)
    # Set by the code that writes the entry, because the hash below covers it.
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    # Tamper evidence: each entry holds the hash of the one before it and a hash of its own content, so an
    # entry that is changed, removed or slipped in breaks the chain (see audit.services.verify_chain).
    # Entries written before this was added have both empty.
    prev_hash = models.CharField(max_length=64, blank=True, default="")
    entry_hash = models.CharField(max_length=64, blank=True, default="")

    class Meta:
        ordering = ["-id"]
        indexes = [models.Index(fields=["entity_type", "entity_id"], name="audit_entity_idx")]
        default_permissions = ()

    def __str__(self) -> str:
        return f"{self.created_at:%Y-%m-%d %H:%M} {self.actor_label or 'system'} {self.action}"
