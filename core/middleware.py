"""Request correlation ids and security response headers."""

from __future__ import annotations

import contextvars
import logging
import re
import secrets
import uuid

from django.conf import settings
from django.http import HttpResponseBadRequest

_request_id: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="-")
_SAFE_REQUEST_ID = re.compile(r"^[A-Za-z0-9-]{8,64}$")
_NO_STORE_PREFIXES = ("/portal/", "/dashboard/", "/api/", "/accounts/", "/checkout/", "/orders/", "/admin/")
# Only these pinned library versions may be loaded from the public code hosts: allowing a whole
# host would let any injected tag run anything published there. A script tag also needs the nonce
# or an exact path below, and carries an integrity hash in its template.
_TABLER = "https://cdn.jsdelivr.net/npm/@tabler/icons-webfont@3.31.0/"
_TOM_SELECT = "https://cdn.jsdelivr.net/npm/tom-select@2.3.1/"
_TINYMCE = "https://cdnjs.cloudflare.com/ajax/libs/tinymce/6.8.2/"  # loads its own plugins and skins


def current_request_id() -> str:
    return _request_id.get()


def get_client_ip(request) -> str | None:
    """
    Client address for audit and rate limiting.

    ``X-Real-IP`` is honoured only when the deployment declares that a trusted proxy sets it;
    otherwise any client could spoof it.
    """
    if request is None:
        return None
    if getattr(settings, "TRUST_PROXY_HEADERS", False):
        forwarded = request.META.get("HTTP_X_REAL_IP", "").strip()
        if forwarded:
            return forwarded
    return request.META.get("REMOTE_ADDR") or None


class RequestIdLogFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = _request_id.get()
        return True


class RequestContextMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        incoming = request.META.get("HTTP_X_REQUEST_ID", "")
        request_id = incoming if _SAFE_REQUEST_ID.match(incoming) else uuid.uuid4().hex
        request.request_id = request_id
        token = _request_id.set(request_id)
        try:
            response = self.get_response(request)
        finally:
            _request_id.reset(token)
        response["X-Request-ID"] = request_id
        return response


def _has_null_character(data) -> bool:
    return any("\x00" in key or any("\x00" in value for value in values) for key, values in data.lists())


class RejectNullCharactersMiddleware:
    """
    Refuse requests carrying the NUL character.

    PostgreSQL can neither store nor compare it, so a lookup with one would end in a server
    error. No browser form sends it.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        bad = chr(0) in request.path_info or _has_null_character(request.GET)
        if not bad and request.method == "POST":
            # Parsing a multipart body would take it away from callbacks that check a signature
            # over the raw bytes, so those (the CSRF-exempt ones) are left alone.
            multipart = request.content_type == "multipart/form-data" and not getattr(view_func, "csrf_exempt", False)
            if multipart or request.content_type == "application/x-www-form-urlencoded":
                bad = _has_null_character(request.POST)
        if bad:
            return HttpResponseBadRequest("The request contains characters that are not allowed.")
        return None


class SecurityHeadersMiddleware:
    """Content Security Policy with a per-request script nonce, plus cache and permission headers."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.csp_nonce = secrets.token_urlsafe(16)
        response = self.get_response(request)
        if "Content-Security-Policy" not in response:
            response["Content-Security-Policy"] = self._policy(request)
        response.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        if request.path.startswith(_NO_STORE_PREFIXES) and "Cache-Control" not in response:
            response["Cache-Control"] = "no-store"
        return response

    @staticmethod
    def _policy(request) -> str:
        if request.path.startswith("/admin/"):
            script = "'self' 'unsafe-inline'"
        else:
            script = (
                f"'self' 'nonce-{request.csp_nonce}' https://checkout.razorpay.com "
                f"https://connect.facebook.net {_TINYMCE}"
            )
        directives = [
            "default-src 'self'",
            f"script-src {script}",
            f"style-src 'self' 'unsafe-inline' {_TABLER} {_TOM_SELECT} {_TINYMCE}",
            "img-src 'self' data: blob: https:",
            f"font-src 'self' data: {_TABLER} {_TINYMCE}",
            "connect-src 'self' https://api.razorpay.com https://lumberjack.razorpay.com "
            # postalpincode.in: the checkout looks up post offices for a PIN code.
            f"https://www.facebook.com {_TINYMCE} https://api.postalpincode.in",
            "frame-src 'self' https://api.razorpay.com https://checkout.razorpay.com "
            "https://www.youtube.com https://player.vimeo.com",
            "object-src 'none'",
            "base-uri 'self'",
            "form-action 'self' https://api.razorpay.com",
            "frame-ancestors 'none'",
        ]
        return "; ".join(directives)
