"""
Test settings. Runs on PostgreSQL, never touches the network, never reads real credentials.
"""

import os
import socket

# Blank every external credential BEFORE base reads .env (read_env never overrides set variables).
for _name in (
    "EMAIL_HOST_USER",
    "EMAIL_HOST_PASSWORD",
    "INDIA_POST_BASE_URL",
    "INDIA_POST_USERNAME",
    "INDIA_POST_PASSWORD",
    "INDIA_POST_CUSTOMER_ID",
    "INDIA_POST_CONTRACT_ID_SP",
    "INDIA_POST_CONTRACT_ID_BP",
    "INDIA_POST_WEBHOOK_TOKEN",
    "META_PIXEL_ID",
    "META_CAPI_ACCESS_TOKEN",
    "RAZORPAY_KEY_ID",
    "RAZORPAY_KEY_SECRET",
    "RAZORPAY_WEBHOOK_SECRET",
    "GOOGLE_CLIENT_ID",
):
    os.environ[_name] = ""
os.environ["USE_S3"] = "False"
os.environ["RETURNS_ENABLED"] = "False"

_real_connect = socket.socket.connect


def _local_only_connect(self, address):
    if isinstance(address, tuple) and address[0] not in ("127.0.0.1", "::1", "localhost"):
        raise OSError(f"Outbound network is blocked during tests: {address!r}")
    return _real_connect(self, address)


socket.socket.connect = _local_only_connect

from .base import *  # noqa: E402, F401, F403
from .base import DATABASES, REST_FRAMEWORK  # noqa: E402

DEBUG = False
ALLOWED_HOSTS = ["testserver", "localhost", "127.0.0.1"]
SECRET_KEY = "test-only-secret-key-not-used-anywhere-else-0123456789"

# Concurrency tests open one connection per thread; a small pool would serialise them.
DATABASES["default"]["OPTIONS"].pop("pool", None)

# Both aliases share one store (no prefix), so clearing the cache between tests resets limits too.
CACHES = {
    alias: {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "test"}
    for alias in ("default", "guard")
}
CELERY_TASK_ALWAYS_EAGER = True
CELERY_TASK_EAGER_PROPAGATES = True
EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
ALLOW_DERIVED_FIELD_KEY = True  # tests only; production requires FIELD_ENCRYPTION_KEYS
PRIVATE_MEDIA_ROOT = BASE_DIR / ".test_private_media"  # noqa: F405
MEDIA_ROOT = BASE_DIR / ".test_media"  # noqa: F405
REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"] = {"anon": "10000/min", "user": "10000/min", "sensitive": "10000/min"}
