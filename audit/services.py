"""The single way to write audit entries."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from audit.models import AuditLog
from core.middleware import current_request_id, get_client_ip

_SENSITIVE_FRAGMENTS = (
    "password",
    "otp",
    "secret",
    "token_hash",
    "account_number",
    "document_number",
    "api_key",
)


def _clean(value: Any) -> Any:
    """Make a value JSON-safe and drop anything that looks like a credential."""
    if isinstance(value, dict):
        return {
            str(key): "[redacted]"
            if any(fragment in str(key).lower() for fragment in _SENSITIVE_FRAGMENTS)
            else _clean(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_clean(item) for item in value]
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def record(
    *,
    action: str,
    actor=None,
    entity=None,
    before: dict | None = None,
    after: dict | None = None,
    reason: str = "",
    request=None,
) -> AuditLog:
    """
    Write one audit entry.

    Call inside the same transaction as the change it describes, so both commit or neither does.
    """
    if actor is None and request is not None:
        actor = getattr(request, "user", None)
    if actor is not None and not getattr(actor, "is_authenticated", False):
        actor = None
    request_id = current_request_id()
    return AuditLog.objects.create(
        actor=actor,
        actor_label=actor.get_username() if actor else "",
        action=action,
        entity_type=entity._meta.label_lower if entity is not None else "",
        entity_id=str(entity.pk) if entity is not None else "",
        before=_clean(before) if before is not None else None,
        after=_clean(after) if after is not None else None,
        reason=reason or "",
        ip_address=get_client_ip(request),
        request_id="" if request_id == "-" else request_id,
    )
