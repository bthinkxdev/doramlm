"""Cross-app signal definitions for the accounts app."""

from __future__ import annotations

import django.dispatch
from django.contrib.auth import get_user_model
from django.contrib.auth.signals import user_logged_in, user_logged_out, user_login_failed
from django.dispatch import receiver
from django.utils import timezone

from accounts.models import LoginEvent, UserSession
from core.middleware import get_client_ip
from core.selectors import get_default_currency

gift_reminder_due = django.dispatch.Signal()


def _ensure_shopping_profile(user) -> None:
    """Anyone who signs in can shop: members and staff may never have bought anything yet."""
    from accounts.services import ensure_customer_profile_for_user

    if get_default_currency() is not None:
        ensure_customer_profile_for_user(user=user)


@receiver(user_logged_in, dispatch_uid="accounts.track_login")
def track_login(sender, request, user, **kwargs):
    if request is None:
        return
    _ensure_shopping_profile(user)
    ip = get_client_ip(request)
    agent = request.META.get("HTTP_USER_AGENT", "")[:255]
    LoginEvent.objects.create(
        user=user, identifier=user.get_username()[:254], success=True, ip_address=ip, user_agent=agent
    )
    if request.session.session_key:
        UserSession.objects.update_or_create(
            session_key=request.session.session_key,
            defaults={"user": user, "ip_address": ip, "user_agent": agent, "revoked_at": None},
        )


@receiver(user_login_failed, dispatch_uid="accounts.track_failed_login")
def track_failed_login(sender, credentials, request=None, **kwargs):
    identifier = str(credentials.get("username", ""))[:254]
    LoginEvent.objects.create(
        user=get_user_model().objects.filter(username=identifier).first(),
        identifier=identifier,
        success=False,
        ip_address=get_client_ip(request),
        user_agent=request.META.get("HTTP_USER_AGENT", "")[:255] if request else "",
    )


@receiver(user_logged_out, dispatch_uid="accounts.track_logout")
def track_logout(sender, request, user, **kwargs):
    if request is not None and request.session.session_key:
        UserSession.objects.filter(session_key=request.session.session_key).update(revoked_at=timezone.now())
