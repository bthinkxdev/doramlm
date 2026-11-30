"""Field-level encryption for sensitive values (bank accounts, identity numbers)."""

from __future__ import annotations

import base64
import hashlib

from cryptography.fernet import Fernet, MultiFernet
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured


def _cipher() -> MultiFernet:
    keys = list(settings.FIELD_ENCRYPTION_KEYS)
    if not keys:
        if not (settings.DEBUG or getattr(settings, "ALLOW_DERIVED_FIELD_KEY", False)):
            raise ImproperlyConfigured("FIELD_ENCRYPTION_KEYS is not set.")
        # Development only; production settings refuse to start without real keys.
        digest = hashlib.sha256(("field-key:" + settings.SECRET_KEY).encode()).digest()
        keys = [base64.urlsafe_b64encode(digest).decode()]
    return MultiFernet([Fernet(key) for key in keys])


def encrypt(plaintext: str) -> str:
    return _cipher().encrypt(plaintext.encode()).decode()


def decrypt(token: str) -> str:
    return _cipher().decrypt(token.encode()).decode()


def mask(value: str, visible: int = 4) -> str:
    """``XXXXXX1234`` style masking for display."""
    tail = value[-visible:] if len(value) > visible else ""
    return "X" * max(len(value) - len(tail), 0) + tail
