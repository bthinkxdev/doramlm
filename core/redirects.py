"""Where to send people. Never redirect to another site because a request asked us to."""

from __future__ import annotations

from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme


def safe_next(request, candidate: str | None, default: str) -> str:
    """``candidate`` if it is an address on this site, otherwise ``default``."""
    # A bare word would be read by redirect() as the name of a page and crash if unknown.
    if candidate and candidate.startswith(("/", "http://", "https://")) and url_has_allowed_host_and_scheme(
        candidate, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return candidate
    return default


def home_url(user) -> str:
    """The dashboard this person works in. Visitors who are not signed in get the sign-in page."""
    from dashboard.access import user_can_access_dashboard
    from members.models import Member

    if not user.is_authenticated:
        return reverse("accounts:login")
    if user_can_access_dashboard(user):
        return reverse("dashboard:home")
    if Member.objects.filter(user=user).exists():
        return reverse("portal:home")
    return reverse("accounts:dashboard")
