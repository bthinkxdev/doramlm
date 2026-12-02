"""Template context processors for storefront chrome."""

from __future__ import annotations

import functools
import hashlib
from pathlib import Path
from typing import Any

from django.conf import settings
from django.http import HttpRequest
from django.utils.functional import SimpleLazyObject

from core import meta_pixel
from core.branding import brand_logo_url, brand_name
from cart.selectors import (
    get_cart_count,
    get_wishlist_count,
    get_wishlist_product_ids,
)
from catalog.selectors import get_category_tree
from core.selectors import get_default_currency, get_display_currency
from core.services import get_site_settings


@functools.lru_cache(maxsize=1)
def asset_version() -> str:
    """
    Changes whenever a script or stylesheet of the member and admin screens changes.

    Static files are not renamed on release, so without this a browser can keep running an old script
    against a new page (a button that shows but does nothing). It is worked out once per process.
    """
    digest = hashlib.sha1()
    for folder in settings.STATICFILES_DIRS:
        for sub in ("ui", "dashboard"):
            for path in sorted((Path(folder) / sub).rglob("*")):
                if path.suffix in (".js", ".css"):
                    info = path.stat()
                    digest.update(f"{path.name}:{info.st_size}:{int(info.st_mtime)}".encode())
    return digest.hexdigest()[:10]


def platform(request: HttpRequest) -> dict[str, Any]:
    """Brand, script nonce and who is signed in. Cheap: queries run only if a template asks."""
    user = getattr(request, "user", None)

    def current_member():
        if user is None or not user.is_authenticated:
            return None
        return getattr(user, "member", None)

    def permissions():
        from dashboard.access import admin_permissions

        return admin_permissions(user)

    return {
        "brand_name": SimpleLazyObject(brand_name),
        "brand_logo": SimpleLazyObject(brand_logo_url),
        "csp_nonce": getattr(request, "csp_nonce", ""),
        "asset_version": asset_version(),
        "member": SimpleLazyObject(current_member),
        "admin_perms": SimpleLazyObject(permissions),
    }


def storefront(request: HttpRequest) -> dict[str, Any]:
    """Inject navigation, cart, and locale data into every template."""
    default_currency = get_default_currency()
    session_currency = request.session.get("storefront_currency", "")
    display_currency = get_display_currency(request)
    wishlist_product_ids = get_wishlist_product_ids(request=request)
    
    from cms.models import Page

    site_settings = get_site_settings()

    return {
        "meta_pixel_id": meta_pixel.pixel_id(site_settings),
        "site_settings": site_settings,
        "category_tree": get_category_tree(),
        "cart_count": get_cart_count(request=request),
        "wishlist_count": get_wishlist_count(request=request),
        "wishlist_product_ids": wishlist_product_ids,
        "default_currency": default_currency,
        "display_currency": display_currency,
        "session_language": request.session.get("django_language", ""),
        "session_currency": session_currency,

        "shell_only": request.META.get("HTTP_X_SHELL_RERENDER") == "true",
        "cms_pages": Page.objects.filter(is_published=True),
    }
