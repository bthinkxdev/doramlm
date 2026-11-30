"""Queue best-effort background work without letting a broker outage break the operation."""

from __future__ import annotations

import logging

from django.db import transaction

logger = logging.getLogger(__name__)


def enqueue_after_commit(task, **kwargs) -> None:
    """
    Send ``task`` once the surrounding transaction commits. A failure is logged and swallowed.

    Use this for notifications and similar follow-ups. Work that must not be lost goes through
    the outbox (``events.services.publish``) instead.
    """

    def send() -> None:
        try:
            task.delay(**kwargs)
        except Exception:
            logger.exception("Could not queue %s", task.name)

    transaction.on_commit(send)
