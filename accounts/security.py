"""Who is privileged, sign-in throttling and session control."""

from __future__ import annotations

import hashlib

from django.contrib.sessions.models import Session
from core.caching import guard_cache as cache
from django.db import transaction
from django.utils import timezone

from accounts.models import UserSession
from dashboard.access import user_can_access_dashboard


# --- who is privileged ---------------------------------------------------------------------------
def is_staff_user(user) -> bool:
    if user is None or not user.is_authenticated:
        return False
    return user.is_superuser or user.is_staff or user_can_access_dashboard(user)


def requires_password_login(user) -> bool:
    """Staff and members hold money or authority: an emailed code alone must not open them."""
    from members.models import Member

    return is_staff_user(user) or Member.objects.filter(user=user).exists()


# --- throttling ----------------------------------------------------------------------------------
def _throttle_key(scope: str, identifier: str) -> str:
    digest = hashlib.sha256(identifier.strip().lower().encode()).hexdigest()[:32]
    return f"throttle:{scope}:{digest}"


def is_throttled(scope: str, identifier: str, *, limit: int) -> bool:
    return int(cache.get(_throttle_key(scope, identifier)) or 0) >= limit


def record_attempt(scope: str, identifier: str, *, window: int) -> int:
    key = _throttle_key(scope, identifier)
    cache.add(key, 0, window)
    try:
        return cache.incr(key)
    except ValueError:
        cache.set(key, 1, window)
        return 1


def clear_attempts(scope: str, identifier: str) -> None:
    cache.delete(_throttle_key(scope, identifier))


# --- sessions ------------------------------------------------------------------------------------
def active_sessions(user):
    live = set(
        Session.objects.filter(
            session_key__in=UserSession.objects.filter(user=user, revoked_at__isnull=True).values("session_key"),
            expire_date__gt=timezone.now(),
        ).values_list("session_key", flat=True)
    )
    return UserSession.objects.filter(user=user, session_key__in=live).order_by("-created_at")


@transaction.atomic
def revoke_sessions(user, *, session_id: int | None = None, keep_key: str = "") -> int:
    records = UserSession.objects.select_for_update().filter(user=user, revoked_at__isnull=True)
    if session_id is not None:
        records = records.filter(pk=session_id)
    records = records.exclude(session_key=keep_key)
    keys = list(records.values_list("session_key", flat=True))
    Session.objects.filter(session_key__in=keys).delete()
    records.update(revoked_at=timezone.now())
    return len(keys)
