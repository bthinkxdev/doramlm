"""
Demonstration mode: a separate database and media folders holding only invented people.

Use it to show the platform to a client without touching, or revealing, real data::

    set DJANGO_SETTINGS_MODULE=config.settings.demo
    python manage.py migrate
    python manage.py seed_demo
    python manage.py runserver

Nothing here can reach a payment provider, courier, email service or analytics account.
"""

import os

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
    "SENTRY_DSN",
):
    os.environ[_name] = ""
os.environ["USE_S3"] = "False"
os.environ["RETURNS_ENABLED"] = "False"
os.environ["SECRET_KEY"] = "demo-database-only-key-not-used-anywhere-else-0123456789"
os.environ["DATABASE_URL"] = "sqlite:///db.demo.sqlite3"  # replaced below; keeps base.py from complaining

from .dev import *  # noqa: E402, F401, F403
from .base import BASE_DIR, DATABASES  # noqa: E402

DEMO_MODE = True
DEBUG = True
SECRET_KEY = "demo-database-only-key-not-used-anywhere-else-0123456789"

DATABASES["default"]["NAME"] = BASE_DIR / "db.demo.sqlite3"
MEDIA_ROOT = BASE_DIR / "demo_media"
PRIVATE_MEDIA_ROOT = BASE_DIR / "demo_private_media"
EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"
CELERY_TASK_ALWAYS_EAGER = True
CELERY_TASK_EAGER_PROPAGATES = True
