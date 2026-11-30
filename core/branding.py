"""The project's name and logo, as the administrator set them under Settings."""

from django.conf import settings
from django.templatetags.static import static


def brand_name() -> str:
    from core.services import get_site_settings

    return get_site_settings().site_name or settings.BRAND_NAME


def brand_logo_url() -> str:
    """The uploaded logo, or the built-in mark."""
    from core.services import get_site_settings

    logo = get_site_settings().logo
    return logo.url if logo else static("ui/icon.svg")


def titled(title: str) -> str:
    return f"{title} | {brand_name()}"
