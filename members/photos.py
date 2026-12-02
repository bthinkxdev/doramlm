"""Member profile photos: checked, cropped square and re-encoded, so only clean pixels are kept."""

from __future__ import annotations

import io
import uuid

from django.core.files.base import ContentFile
from PIL import Image, ImageOps, UnidentifiedImageError

from core.exceptions import BusinessError
from members.models import Member

MAX_BYTES = 3 * 1024 * 1024
MAX_PIXELS = 25_000_000
MIN_SIDE = 64
SIZE = 512
ALLOWED_FORMATS = {"JPEG", "PNG", "WEBP"}


def photo_url(member) -> str:
    """The address of the member's photo, or "" when they have none."""
    return member.photo.url if member is not None and getattr(member, "photo", None) else ""


def clean_photo(upload) -> ContentFile:
    """
    Validate an uploaded picture and return a square JPEG of it.

    The client's file name and content type are ignored. Re-encoding drops any metadata, such as
    the place a phone photo was taken.
    """
    if upload is None:
        raise BusinessError("Choose a photo.", code="invalid_photo")
    if upload.size > MAX_BYTES:
        raise BusinessError(f"The photo must be {MAX_BYTES // (1024 * 1024)} MB or smaller.", code="invalid_photo")
    upload.seek(0)
    data = upload.read()
    try:
        picture = Image.open(io.BytesIO(data))
        picture.verify()
        picture = Image.open(io.BytesIO(data))  # verify() leaves an image unusable
        if picture.format not in ALLOWED_FORMATS:
            raise BusinessError("Use a JPG, PNG or WebP picture.", code="invalid_photo")
        width, height = picture.size
        if width * height > MAX_PIXELS:
            raise BusinessError("That picture is too large. Use one under 25 megapixels.", code="invalid_photo")
        if min(width, height) < MIN_SIDE:
            raise BusinessError(f"The picture must be at least {MIN_SIDE} pixels on each side.", code="invalid_photo")
        picture = ImageOps.exif_transpose(picture).convert("RGB")
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError) as exc:
        raise BusinessError("That file is not a picture we can read.", code="invalid_photo") from exc
    square = ImageOps.fit(picture, (SIZE, SIZE), method=Image.Resampling.LANCZOS)
    buffer = io.BytesIO()
    square.save(buffer, "JPEG", quality=88, optimize=True)
    return ContentFile(buffer.getvalue())


def set_photo(member: Member, upload) -> Member:
    """Replace the member's photo. The file name is random, so one member cannot overwrite another's."""
    content = clean_photo(upload)
    previous = member.photo.name
    member.photo.save(f"{member.member_id.lower()}-{uuid.uuid4().hex[:12]}.jpg", content, save=False)
    member.save(update_fields=["photo", "updated_at"])
    if previous and previous != member.photo.name:
        member.photo.storage.delete(previous)  # the old picture must not stay reachable by its address
    return member


def remove_photo(member: Member) -> Member:
    if member.photo:
        member.photo.delete(save=False)  # the member's own upload
        member.photo = ""
        member.save(update_fields=["photo", "updated_at"])
    return member
