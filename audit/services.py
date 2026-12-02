"""The single way to write audit entries."""

from __future__ import annotations

import contextvars
import hashlib
import ipaddress
import json
from datetime import date, datetime
from datetime import timezone as dt_timezone
from decimal import Decimal
from typing import Any

from django.db import connection, transaction
from django.utils import timezone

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


# Whether the current request has written any entry. The admin safety net uses it to catch a write that
# a view forgot to log (see dashboard.middleware).
_written: contextvars.ContextVar[list | None] = contextvars.ContextVar("audit_written", default=None)
_CHAIN_LOCK = 7_330_001  # PostgreSQL advisory lock: entries are chained one at a time


def start_tracking():
    return _written.set([])


def stop_tracking(token) -> int:
    count = len(_written.get() or [])
    _written.reset(token)
    return count


def _normal_ip(value) -> str:
    try:
        return ipaddress.ip_address(str(value)).compressed if value else ""
    except ValueError:
        return ""


def digest(*, prev_hash, actor_label, action, entity_type, entity_id, before, after, reason, ip_address, request_id, created_at) -> str:
    """SHA-256 over everything an entry says, plus the hash before it. Stable across database round trips."""
    payload = json.dumps(
        {
            "prev": prev_hash,
            "actor": actor_label,
            "action": action,
            "entity_type": entity_type,
            "entity_id": entity_id,
            "before": before,
            "after": after,
            "reason": reason,
            "ip": _normal_ip(ip_address),
            "request": request_id,
            "at": created_at.astimezone(dt_timezone.utc).isoformat(),
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    )
    return hashlib.sha256(payload.encode()).hexdigest()


def _digest_of(entry: AuditLog) -> str:
    return digest(
        prev_hash=entry.prev_hash,
        actor_label=entry.actor_label,
        action=entry.action,
        entity_type=entry.entity_type,
        entity_id=entry.entity_id,
        before=entry.before,
        after=entry.after,
        reason=entry.reason,
        ip_address=entry.ip_address,
        request_id=entry.request_id,
        created_at=entry.created_at,
    )


def record(
    *,
    action: str,
    actor=None,
    entity=None,
    entity_ref: tuple[str, object] | None = None,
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
    request_id = "" if request_id == "-" else request_id
    fields = {
        "actor_label": actor.get_username() if actor else "",
        "action": action,
        "entity_type": entity._meta.label_lower if entity is not None else (entity_ref[0] if entity_ref else ""),
        "entity_id": str(entity.pk) if entity is not None else (str(entity_ref[1]) if entity_ref else ""),
        "before": _clean(before) if before is not None else None,
        "after": _clean(after) if after is not None else None,
        "reason": reason or "",
        "ip_address": get_client_ip(request),
        "request_id": request_id,
    }
    with transaction.atomic():
        if connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_xact_lock(%s)", [_CHAIN_LOCK])
        previous = AuditLog.objects.order_by("-id").values_list("entry_hash", flat=True).first() or ""
        now = timezone.now()
        entry = AuditLog.objects.create(
            actor=actor,
            created_at=now,
            prev_hash=previous,
            entry_hash=digest(prev_hash=previous, created_at=now, **fields),
            **fields,
        )
    written = _written.get()
    if written is not None:
        written.append(entry.pk)
    return entry


def verify_chain(*, last: int | None = None) -> dict:
    """
    Check the chain of hashed entries: every entry's own hash, and the link to the entry before it.

    ``last`` limits the check to the most recent entries (the page uses it); the command checks all.
    Entries from before the chain existed have no hash and are not covered.
    """
    hashed = AuditLog.objects.exclude(entry_hash="").order_by("id")
    if last:
        window = list(hashed.order_by("-id")[: last + 1])[::-1]
    else:
        window = list(hashed)
    problems: list[str] = []
    for index, entry in enumerate(window):
        if _digest_of(entry) != entry.entry_hash:
            problems.append(f"#{entry.pk}: the content no longer matches its hash")
        if index and entry.prev_hash != window[index - 1].entry_hash:
            problems.append(f"#{entry.pk}: the link to the previous entry is broken (an entry was removed or inserted)")
    first = window[0] if window else None
    if first is not None and AuditLog.objects.filter(entry_hash="", pk__gt=first.pk).exists():
        problems.append("an entry without a hash exists after the chain began")
    return {"checked": max(len(window) - (1 if last and len(window) > last else 0), 0), "problems": problems}
