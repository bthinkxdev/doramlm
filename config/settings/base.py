"""Settings shared by every environment."""

from pathlib import Path

import environ
from celery.schedules import crontab
from django.core.exceptions import ImproperlyConfigured

from config.env import load_env_file

env = environ.Env()

BASE_DIR = Path(__file__).resolve().parent.parent.parent

load_env_file(BASE_DIR / ".env")

DEV_SECRET_KEY = "django-insecure-dev-only-change-in-production"
SECRET_KEY = env("SECRET_KEY", default=DEV_SECRET_KEY)
DEBUG = env.bool("DEBUG", default=False)
ALLOWED_HOSTS = env.list("ALLOWED_HOSTS", default=["localhost", "127.0.0.1"])

BRAND_NAME = env("BRAND_NAME", default="Dora LLM")
SITE_URL = env("SITE_URL", default="http://127.0.0.1:8000").rstrip("/")

LOCAL_APPS = [
    # platform foundation
    "core",
    "audit",
    "events",
    "accounts",
    # commerce
    "catalog",
    "cart",
    "checkout",
    "orders",
    "payments",
    "delivery",
    "recurring",
    "marketing",
    "cms",
    "notifications",
    "reports",
    "delhivery",
    "indiapost",
    "shipnext",
    "returns",
    # network business
    "members",
    "network",
    "ledger",
    "tokens",
    "compensation",
    "payouts",
    "support",
    # interfaces
    "dashboard",
    "portal",
    "api",
]

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.sitemaps",
    "rest_framework",
] + LOCAL_APPS

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "core.middleware.RequestContextMiddleware",
    "core.middleware.SecurityHeadersMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "core.middleware.RejectNullCharactersMiddleware",  # after CSRF, which reads form posts first
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "dashboard.middleware.AdminWriteAuditMiddleware",  # after authentication: it needs to know who wrote
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "django.template.context_processors.i18n",
                "django.template.context_processors.csrf",
                "core.context_processors.platform",
                "core.context_processors.storefront",
                "dashboard.context_processors.dashboard_chrome",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

# --- Database ------------------------------------------------------------------------------
# PostgreSQL is the supported database: financial integrity depends on its row locks and
# triggers. A sqlite:/// URL is a temporary stand-in for local work; production refuses it.
DATABASE_URL = env("DATABASE_URL", default="")
USING_SQLITE = DATABASE_URL.startswith("sqlite:///")
if USING_SQLITE:
    # A relative path is relative to the project folder.
    _sqlite_file = (BASE_DIR / DATABASE_URL.removeprefix("sqlite:///")).resolve()
    if _sqlite_file == BASE_DIR / "db.sqlite3":
        raise ImproperlyConfigured(
            "db.sqlite3 holds the original store data. Copy it, e.g. to db.temp.sqlite3, and use the copy."
        )
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": _sqlite_file,
            "OPTIONS": {
                # Take the write lock when a transaction starts, standing in for row locks.
                "transaction_mode": "IMMEDIATE",
                "timeout": 20,
                "init_command": "PRAGMA journal_mode=WAL;",
            },
        }
    }
elif DATABASE_URL.startswith(("postgres://", "postgresql://")):
    DATABASES = {"default": env.db("DATABASE_URL")}
    # The psycopg pool manages connection lifetime; Django forbids CONN_MAX_AGE with it.
    DATABASES["default"]["CONN_MAX_AGE"] = 0
    DATABASES["default"]["CONN_HEALTH_CHECKS"] = True
    DATABASES["default"]["OPTIONS"] = {
        "connect_timeout": env.int("DB_CONNECT_TIMEOUT", default=10),
        "options": env(
            "DB_STATEMENT_TIMEOUT_OPTIONS",
            default="-c statement_timeout=30000 -c lock_timeout=10000",
        ),
        "pool": {
            "min_size": env.int("DB_POOL_MIN_SIZE", default=2),
            "max_size": env.int("DB_POOL_MAX_SIZE", default=10),
        },
    }
else:
    raise ImproperlyConfigured(
        "Set DATABASE_URL to a PostgreSQL URL, e.g. postgres://user:password@127.0.0.1:5432/dora "
        "(for temporary local work only: sqlite:///db.temp.sqlite3)."
    )

REDIS_URL = env("REDIS_URL", default="redis://localhost:6379/0")
_REDIS_OPTIONS = {
    "CLIENT_CLASS": "django_redis.client.DefaultClient",
    "SOCKET_CONNECT_TIMEOUT": 2,
    "SOCKET_TIMEOUT": 2,
}
CACHES = {
    # Page and content caching. If Redis is unreachable a lookup is simply a miss, so the shop
    # keeps working and payments are still recorded.
    "default": {
        "BACKEND": "django_redis.cache.RedisCache",
        "LOCATION": REDIS_URL,
        "OPTIONS": {**_REDIS_OPTIONS, "IGNORE_EXCEPTIONS": True},
    },
    # Rate limits and challenge answers. Errors propagate: a limit is never silently skipped.
    "guard": {
        "BACKEND": "django_redis.cache.RedisCache",
        "LOCATION": REDIS_URL,
        "KEY_PREFIX": "guard",
        "OPTIONS": _REDIS_OPTIONS,
    },
}
DJANGO_REDIS_LOG_IGNORED_EXCEPTIONS = True

# --- Background work ------------------------------------------------------------------------
CELERY_BROKER_URL = env("CELERY_BROKER_URL", default="redis://localhost:6379/1")
CELERY_RESULT_BACKEND = env("CELERY_RESULT_BACKEND", default="redis://localhost:6379/2")
CELERY_ACCEPT_CONTENT = ["json"]
CELERY_TASK_SERIALIZER = "json"
CELERY_RESULT_SERIALIZER = "json"
CELERY_TIMEZONE = "Asia/Kolkata"
CELERY_TASK_ACKS_LATE = True
# Nothing reads task return values. Without this, queueing a task also contacts the result store
# and blocks the web request for about a minute when Redis is down.
CELERY_TASK_IGNORE_RESULT = True
CELERY_BROKER_TRANSPORT_OPTIONS = {"socket_connect_timeout": 1, "max_retries": 0}
CELERY_TASK_REJECT_ON_WORKER_LOST = True
# Publishing must fail fast when the broker is down; the outbox sweep recovers the work.
CELERY_BROKER_CONNECTION_TIMEOUT = 2
CELERY_TASK_PUBLISH_RETRY = False
CELERY_BEAT_SCHEDULE = {
    "cancel-stale-orders": {"task": "orders.tasks.cancel_stale_pending_orders", "schedule": 3600.0},
    "outbox-sweep": {"task": "events.tasks.process_pending", "schedule": 30.0},
    "release-expired-stock-reservations": {
        "task": "release_expired_stock_reservations",
        "schedule": 60.0,
    },
    "release-held-commissions": {
        "task": "compensation.tasks.release_due_commissions",
        "schedule": 900.0,
    },
    "binary-matching": {
        "task": "compensation.tasks.run_binary_matching",
        "schedule": crontab(hour=1, minute=0),
    },
    # Pays each Monday's pair income. Running it daily is harmless and repairs a missed run.
    "pair-settlement": {
        "task": "compensation.tasks.run_pair_settlement",
        "schedule": crontab(hour=0, minute=20),
    },
    "expire-tokens": {"task": "tokens.tasks.expire_tokens", "schedule": crontab(hour=1, minute=30)},
    "reconcile-payments": {
        "task": "payments.tasks.reconcile_pending_payments",
        "schedule": 900.0,
    },
    "reconcile-ledgers": {
        "task": "ledger.tasks.run_reconciliation",
        "schedule": crontab(hour=2, minute=0),
    },
    "celery-health-check": {"task": "core.tasks.celery_health_check", "schedule": 60.0},
    "recurring-schedules": {
        "task": "recurring.tasks.process_due_schedules",
        "schedule": crontab(hour=0, minute=30),
    },
    "daily-reports": {
        "task": "reports.tasks.aggregate_daily_reports",
        "schedule": crontab(hour=0, minute=10),
    },
    "abandoned-carts": {"task": "marketing.tasks.scan_abandoned_carts", "schedule": 3600.0},
    "sitemap-cache": {"task": "core.tasks.refresh_sitemap_cache", "schedule": crontab(hour=0, minute=45)},
    "indiapost-tracking": {"task": "indiapost.tasks.sync_indiapost_tracking_task", "schedule": 3600.0},
}

# --- Files ------------------------------------------------------------------------------------
STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]
MEDIA_URL = "/media/"
# Keep uploads outside the code folder in production so a release can never overwrite them.
MEDIA_ROOT = Path(env("MEDIA_ROOT", default=str(BASE_DIR / "media")))
# KYC documents and payout proofs. Never served by the web server; only by permission-checked views.
PRIVATE_MEDIA_ROOT = Path(env("PRIVATE_MEDIA_ROOT", default=str(BASE_DIR / "private_media")))
PRIVATE_UPLOAD_MAX_BYTES = 5 * 1024 * 1024
FILE_UPLOAD_MAX_MEMORY_SIZE = 2 * 1024 * 1024
DATA_UPLOAD_MAX_MEMORY_SIZE = 6 * 1024 * 1024

USE_S3 = env.bool("USE_S3", default=False)
if USE_S3:
    AWS_ACCESS_KEY_ID = env("AWS_ACCESS_KEY_ID")
    AWS_SECRET_ACCESS_KEY = env("AWS_SECRET_ACCESS_KEY")
    AWS_STORAGE_BUCKET_NAME = env("AWS_STORAGE_BUCKET_NAME")
    AWS_S3_REGION_NAME = env("AWS_S3_REGION_NAME", default="ap-south-1")
    AWS_S3_CUSTOM_DOMAIN = env("AWS_S3_CUSTOM_DOMAIN", default=None)
    AWS_S3_OBJECT_PARAMETERS = {"CacheControl": "max-age=86400"}
    AWS_DEFAULT_ACL = None
    AWS_QUERYSTRING_AUTH = False
    AWS_S3_FILE_OVERWRITE = False
    STORAGES = {
        "default": {"BACKEND": "storages.backends.s3.S3Storage"},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }
    MEDIA_URL = (
        f"https://{AWS_S3_CUSTOM_DOMAIN}/media/"
        if AWS_S3_CUSTOM_DOMAIN
        else f"https://{AWS_STORAGE_BUCKET_NAME}.s3.{AWS_S3_REGION_NAME}.amazonaws.com/media/"
    )

# --- Authentication and sessions -------------------------------------------------------------
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": 10},
    },
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]
PASSWORD_RESET_TIMEOUT = 3600
LOGIN_URL = "/accounts/login/"
LOGIN_REDIRECT_URL = "/"

SESSION_COOKIE_AGE = 60 * 60 * 24 * 14
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SAMESITE = "Lax"
STAFF_SESSION_AGE = 60 * 60 * 8
LOGIN_FAILURE_LIMIT = 8
LOGIN_FAILURE_WINDOW = 900

SECURE_CROSS_ORIGIN_OPENER_POLICY = "same-origin-allow-popups"
SECURE_REFERRER_POLICY = "same-origin"
X_FRAME_OPTIONS = "DENY"

# Comma-separated Fernet keys; the first encrypts, all decrypt (key rotation).
FIELD_ENCRYPTION_KEYS = env.list("FIELD_ENCRYPTION_KEYS", default=[])

GOOGLE_CLIENT_ID = env("GOOGLE_CLIENT_ID", default="")
ACCOUNTS_OTP_EXPIRY_SECONDS = env.int("ACCOUNTS_OTP_EXPIRY_SECONDS", default=300)
ACCOUNTS_OTP_MAX_ATTEMPTS = env.int("ACCOUNTS_OTP_MAX_ATTEMPTS", default=5)
PHONE_OTP_ENABLED = env.bool("PHONE_OTP_ENABLED", default=False)  # needs a real SMS provider
ACCOUNTS_GUEST_TOKEN_MAX_AGE = env.int("ACCOUNTS_GUEST_TOKEN_MAX_AGE", default=86400)

# --- Business policy switches ---------------------------------------------------------------
# Require a different person to approve compensation plans and settle approved payouts.
COMPENSATION_REQUIRE_SECOND_APPROVER = env.bool("COMPENSATION_REQUIRE_SECOND_APPROVER", default=False)
# Testing and demonstration only: lets administrators edit any plan version, whatever its state, and
# edit the compensation tables in the Django admin. Production refuses to start with this on.
COMPENSATION_UNLOCKED_FOR_TESTING = env.bool("COMPENSATION_UNLOCKED_FOR_TESTING", default=False)
PAYOUT_REQUIRE_SECOND_APPROVER = env.bool("PAYOUT_REQUIRE_SECOND_APPROVER", default=False)
# Manual adjustments at or above these sizes need a second administrator (0 = never).
ADJUSTMENT_SECOND_APPROVAL_PAISE = env.int("ADJUSTMENT_SECOND_APPROVAL_PAISE", default=0)
ADJUSTMENT_SECOND_APPROVAL_TOKENS = env.int("ADJUSTMENT_SECOND_APPROVAL_TOKENS", default=0)
MEMBER_AGREEMENT_VERSION = env("MEMBER_AGREEMENT_VERSION", default="draft-1")
# Deepest binary placement allowed; the materialised path index limits this to about 2000.
BINARY_MAX_DEPTH = env.int("BINARY_MAX_DEPTH", default=1000)

# --- API ---------------------------------------------------------------------------------------
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": ["rest_framework.authentication.SessionAuthentication"],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "DEFAULT_PAGINATION_CLASS": "api.pagination.BoundedPagination",
    "PAGE_SIZE": 20,
    "DEFAULT_THROTTLE_CLASSES": [
        "api.throttling.AnonThrottle",
        "api.throttling.UserThrottle",
    ],
    "DEFAULT_THROTTLE_RATES": {"anon": "60/min", "user": "240/min", "sensitive": "20/min"},
    "EXCEPTION_HANDLER": "api.errors.exception_handler",
    "UNAUTHENTICATED_USER": "django.contrib.auth.models.AnonymousUser",
}

LANGUAGE_CODE = "en"
LANGUAGES = [("en", "English")]
TIME_ZONE = "Asia/Kolkata"
USE_I18N = True
USE_TZ = True
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

from django.contrib.messages import constants as _message_constants  # noqa: E402

MESSAGE_TAGS = {_message_constants.ERROR: "danger"}

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {"request_id": {"()": "core.middleware.RequestIdLogFilter"}},
    "formatters": {
        "structured": {
            "format": "time={asctime} level={levelname} logger={name} request_id={request_id} msg={message}",
            "style": "{",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "structured",
            "filters": ["request_id"],
        },
    },
    "root": {"handlers": ["console"], "level": env("LOG_LEVEL", default="INFO")},
}

# --- Email -------------------------------------------------------------------------------------
EMAIL_HOST = env("EMAIL_HOST", default="localhost")
EMAIL_PORT = env.int("EMAIL_PORT", default=25)
EMAIL_HOST_USER = env("EMAIL_HOST_USER", default="")
EMAIL_HOST_PASSWORD = env("EMAIL_HOST_PASSWORD", default="")
EMAIL_USE_TLS = env.bool("EMAIL_USE_TLS", default=False)
EMAIL_USE_SSL = env.bool("EMAIL_USE_SSL", default=False)
EMAIL_TIMEOUT = env.int("EMAIL_TIMEOUT", default=10)
DEFAULT_FROM_EMAIL = env("DEFAULT_FROM_EMAIL", default="no-reply@example.com")

# --- Payments (secrets come from the environment only) --------------------------------------
RAZORPAY_KEY_ID = env("RAZORPAY_KEY_ID", default="").strip()
RAZORPAY_KEY_SECRET = env("RAZORPAY_KEY_SECRET", default="").strip()
RAZORPAY_WEBHOOK_SECRET = env("RAZORPAY_WEBHOOK_SECRET", default="").strip()

# --- Courier -----------------------------------------------------------------------------------
# no default on purpose: a missing value must fail loudly rather than quietly talk to a test server
INDIA_POST_BASE_URL = env("INDIA_POST_BASE_URL", default="").rstrip("/")
INDIA_POST_USERNAME = env("INDIA_POST_USERNAME", default="")
INDIA_POST_PASSWORD = env("INDIA_POST_PASSWORD", default="")
INDIA_POST_CUSTOMER_ID = env("INDIA_POST_CUSTOMER_ID", default="")
INDIA_POST_CONTRACT_ID_SP = env("INDIA_POST_CONTRACT_ID_SP", default="")
INDIA_POST_CONTRACT_ID_BP = env("INDIA_POST_CONTRACT_ID_BP", default="")
INDIA_POST_ORIGIN_PINCODE = env("INDIA_POST_ORIGIN_PINCODE", default="")
INDIA_POST_ORIGIN_OFFICE_ID = env.int("INDIA_POST_ORIGIN_OFFICE_ID", default=0)
INDIA_POST_SENDER_NAME = env("INDIA_POST_SENDER_NAME", default="")
INDIA_POST_SENDER_MOBILE = env("INDIA_POST_SENDER_MOBILE", default="")
INDIA_POST_SENDER_ADDRESS_LINE1 = env("INDIA_POST_SENDER_ADDRESS_LINE1", default="")
INDIA_POST_SENDER_CITY = env("INDIA_POST_SENDER_CITY", default="")
INDIA_POST_SENDER_STATE = env("INDIA_POST_SENDER_STATE", default="")
INDIA_POST_WEBHOOK_TOKEN = env("INDIA_POST_WEBHOOK_TOKEN", default="")

RETURNS_ENABLED = env.bool("RETURNS_ENABLED", default=False)

# --- Analytics ---------------------------------------------------------------------------------
META_PIXEL_ID = env("META_PIXEL_ID", default="").strip()
META_CAPI_ACCESS_TOKEN = env("META_CAPI_ACCESS_TOKEN", default="").strip()
META_TEST_EVENT_CODE = env("META_TEST_EVENT_CODE", default="").strip()
META_API_VERSION = env("META_API_VERSION", default="v21.0")
