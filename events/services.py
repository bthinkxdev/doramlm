"""
Publish and process outbox events.

Delivery is at-least-once. Each handler runs in one transaction with its "done" marker, so its
database effects happen exactly once. Handlers that call external services must be idempotent.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from datetime import timedelta
from typing import Callable

from django.db import IntegrityError, transaction
from django.utils import timezone

from core.middleware import current_request_id
from events.models import OutboxEvent, OutboxStatus

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 8
_handlers: dict[str, dict[str, Callable[[dict], None]]] = defaultdict(dict)


def subscribe(event_type: str):
    """Register a handler. Import the defining module from ``AppConfig.ready``."""

    def register(func: Callable[[dict], None]):
        _handlers[event_type][f"{func.__module__}.{func.__name__}"] = func
        return func

    return register


def publish(event_type: str, payload: dict, *, dedupe_key: str) -> list[OutboxEvent]:
    """Record an event for every subscriber. Must be called inside the business transaction."""
    if not transaction.get_connection().in_atomic_block:
        raise RuntimeError("publish() must run inside transaction.atomic()")
    created = []
    request_id = current_request_id()
    for name in _handlers.get(event_type, {}):
        try:
            with transaction.atomic():
                event = OutboxEvent.objects.create(
                    event_type=event_type,
                    handler=name,
                    dedupe_key=dedupe_key,
                    payload=payload,
                    request_id="" if request_id == "-" else request_id,
                )
        except IntegrityError:
            continue  # already published
        created.append(event)
        transaction.on_commit(lambda pk=event.pk: _enqueue(pk))
    return created


def _enqueue(event_id: int) -> None:
    from events.tasks import process_event_task

    try:
        process_event_task.delay(event_id)
    except Exception:  # broker unavailable: the periodic sweep picks the event up
        logger.warning("Could not enqueue outbox event %s; it will be swept later.", event_id, exc_info=True)


def process_event(event_id: int) -> bool:
    """Run one due event. Returns True when it completed during this call."""
    try:
        with transaction.atomic():
            event = (
                OutboxEvent.objects.select_for_update(skip_locked=True)
                .filter(
                    pk=event_id,
                    status__in=[OutboxStatus.PENDING, OutboxStatus.FAILED],
                    next_attempt_at__lte=timezone.now(),
                )
                .first()
            )
            if event is None:
                return False
            handler = _handlers.get(event.event_type, {}).get(event.handler)
            if handler is None:
                raise LookupError(f"No handler registered as {event.handler}")
            handler(event.payload)
            event.status = OutboxStatus.DONE
            event.attempts += 1
            event.processed_at = timezone.now()
            event.last_error = ""
            event.save(update_fields=["status", "attempts", "processed_at", "last_error"])
        return True
    except Exception as exc:
        logger.exception("Outbox event %s failed", event_id)
        _record_failure(event_id, exc)
        return False


@transaction.atomic
def _record_failure(event_id: int, exc: Exception) -> None:
    event = OutboxEvent.objects.select_for_update().filter(pk=event_id).first()
    if event is None or event.status == OutboxStatus.DONE:
        return
    event.attempts += 1
    event.last_error = f"{type(exc).__name__}: {exc}"[:2000]
    if event.attempts >= MAX_ATTEMPTS:
        event.status = OutboxStatus.DEAD
    else:
        event.status = OutboxStatus.FAILED
        event.next_attempt_at = timezone.now() + timedelta(seconds=min(2**event.attempts * 15, 3600))
    event.save(update_fields=["attempts", "last_error", "status", "next_attempt_at"])


def process_pending(limit: int = 200) -> int:
    ids = list(
        OutboxEvent.objects.filter(
            status__in=[OutboxStatus.PENDING, OutboxStatus.FAILED],
            next_attempt_at__lte=timezone.now(),
        ).values_list("pk", flat=True)[:limit]
    )
    return sum(1 for pk in ids if process_event(pk))


@transaction.atomic
def requeue(event: OutboxEvent) -> None:
    """Give a failed or dead-letter event another set of attempts."""
    locked = OutboxEvent.objects.select_for_update().get(pk=event.pk)
    if locked.status != OutboxStatus.DONE:
        locked.status = OutboxStatus.PENDING
        locked.attempts = 0
        locked.next_attempt_at = timezone.now()
        locked.save(update_fields=["status", "attempts", "next_attempt_at"])
        transaction.on_commit(lambda: _enqueue(locked.pk))
