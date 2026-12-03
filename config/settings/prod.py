"""Production settings: hardened, and refuses to start with unsafe configuration."""

from django.core.exceptions import ImproperlyConfigured

from .base import *  # noqa: F401, F403
from .base import ALLOWED_HOSTS, DEV_SECRET_KEY, FIELD_ENCRYPTION_KEYS, SECRET_KEY, USING_SQLITE, env

DEBUG = False

if USING_SQLITE:
    raise ImproperlyConfigured("Production needs a PostgreSQL DATABASE_URL; SQLite is for temporary local work only.")
if COMPENSATION_UNLOCKED_FOR_TESTING:
    raise ImproperlyConfigured("COMPENSATION_UNLOCKED_FOR_TESTING must be off in production: approved plans must stay locked.")
if SECRET_KEY == DEV_SECRET_KEY or SECRET_KEY.startswith("change-me") or len(SECRET_KEY) < 40:
    raise ImproperlyConfigured("Set a random SECRET_KEY of at least 40 characters.")
if not FIELD_ENCRYPTION_KEYS:
    raise ImproperlyConfigured("Set FIELD_ENCRYPTION_KEYS (see .env.example).")
if "*" in ALLOWED_HOSTS:
    raise ImproperlyConfigured("ALLOWED_HOSTS must list explicit host names.")

_sentry_dsn = env("SENTRY_DSN", default="")
if _sentry_dsn:
    import sentry_sdk
    from sentry_sdk.integrations.celery import CeleryIntegration
    from sentry_sdk.integrations.django import DjangoIntegration

    sentry_sdk.init(
        dsn=_sentry_dsn,
        integrations=[DjangoIntegration(), CeleryIntegration()],
        traces_sample_rate=env.float("SENTRY_TRACES_SAMPLE_RATE", default=0.1),
        send_default_pii=False,
        environment=env("SENTRY_ENVIRONMENT", default="production"),
    )

# nginx (see deploy/) sets X-Real-IP from the connection, replacing any client-sent value.
TRUST_PROXY_HEADERS = env.bool("TRUST_PROXY_HEADERS", default=True)
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_SSL_REDIRECT = env.bool("SECURE_SSL_REDIRECT", default=True)
SECURE_REDIRECT_EXEMPT = [r"^health/"]
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
CSRF_TRUSTED_ORIGINS = env.list("CSRF_TRUSTED_ORIGINS", default=[])
SECURE_HSTS_SECONDS = env.int("SECURE_HSTS_SECONDS", default=31536000)
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
SECURE_HSTS_PRELOAD = True
SECURE_CONTENT_TYPE_NOSNIFF = True
