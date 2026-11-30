"""Validation and storage for private documents (KYC, payout proofs)."""

from __future__ import annotations

import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.storage import FileSystemStorage
from django.utils.deconstruct import deconstructible

_SIGNATURES = {
    "pdf": (b"%PDF-",),
    "png": (b"\x89PNG\r\n\x1a\n",),
    "jpg": (b"\xff\xd8\xff",),
}
CONTENT_TYPES = {"pdf": "application/pdf", "png": "image/png", "jpg": "image/jpeg"}


def validate_document(upload) -> str:
    """
    Check size and real file signature. Returns the canonical extension.

    The client-supplied name and content type are ignored: both are trivially forged.
    """
    if upload is None:
        raise ValidationError("Attach a document.")
    if upload.size > settings.PRIVATE_UPLOAD_MAX_BYTES:
        limit = settings.PRIVATE_UPLOAD_MAX_BYTES // (1024 * 1024)
        raise ValidationError(f"File must be {limit} MB or smaller.")
    upload.seek(0)
    head = upload.read(16)
    upload.seek(0)
    for extension, signatures in _SIGNATURES.items():
        if any(head.startswith(signature) for signature in signatures):
            return extension
    raise ValidationError("Only PDF, PNG or JPEG documents are accepted.")


@deconstructible
class PrivateStorage(FileSystemStorage):
    """Files outside MEDIA_ROOT with no public URL."""

    def __init__(self):
        super().__init__(location=None, base_url=None)

    @property
    def base_location(self):
        return str(settings.PRIVATE_MEDIA_ROOT)

    @property
    def location(self):
        return str(settings.PRIVATE_MEDIA_ROOT)

    def url(self, name):
        raise ValueError("Private documents have no public URL.")


private_storage = PrivateStorage()


def save_private(upload, folder: str) -> str:
    """Validate and store a document under a random name; returns the storage path."""
    extension = validate_document(upload)
    return private_storage.save(f"{folder}/{uuid.uuid4().hex}.{extension}", upload)
