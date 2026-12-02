"""DRF throttles backed by the strict cache, so an outage cannot disable them."""

from rest_framework.throttling import AnonRateThrottle, UserRateThrottle

from core.caching import guard_cache
from core.middleware import get_client_ip


class _TrustedAddress:
    """
    Tell visitors apart by the address the server vouches for.

    DRF's default reads ``X-Forwarded-For``, which any client can invent to get a fresh limit.
    """

    cache = guard_cache

    def get_ident(self, request):
        return get_client_ip(request) or "unknown"


class AnonThrottle(_TrustedAddress, AnonRateThrottle):
    pass


class UserThrottle(_TrustedAddress, UserRateThrottle):
    pass


class SensitiveThrottle(UserThrottle):
    """Tighter limit for sign-in, registration and money-moving requests (per user or address)."""

    scope = "sensitive"
