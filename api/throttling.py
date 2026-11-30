"""DRF throttles backed by the strict cache, so an outage cannot disable them."""

from rest_framework.throttling import AnonRateThrottle, UserRateThrottle

from core.caching import guard_cache


class AnonThrottle(AnonRateThrottle):
    cache = guard_cache


class UserThrottle(UserRateThrottle):
    cache = guard_cache


class SensitiveThrottle(UserThrottle):
    """Tighter limit for sign-in, registration and money-moving requests (per user or address)."""

    scope = "sensitive"
