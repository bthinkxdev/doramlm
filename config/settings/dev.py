"""Development settings: debug on, console email, in-process cache and tasks."""

from .base import *  # noqa: F401, F403
from .base import env

DEBUG = True

ALLOWED_HOSTS = ["localhost", "127.0.0.1", "[::1]"]

EMAIL_BACKEND = env("EMAIL_BACKEND", default="django.core.mail.backends.console.EmailBackend")

if env.bool("USE_LOCAL_SERVICES", default=True):
    # No Redis needed on a developer machine. Set USE_LOCAL_SERVICES=False to use real Redis/Celery.
    CACHES = {
        alias: {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
            "LOCATION": "dora-dev",
            "KEY_PREFIX": alias,
        }
        for alias in ("default", "guard")
    }
    CELERY_TASK_ALWAYS_EAGER = True
    CELERY_TASK_EAGER_PROPAGATES = True
