"""The strict cache for rate limits and challenge answers (see ``CACHES`` in settings)."""

from django.core.cache import caches
from django.utils.connection import ConnectionProxy

# Unlike the default cache, errors propagate, so a limit is never silently skipped.
guard_cache = ConnectionProxy(caches, "guard")
