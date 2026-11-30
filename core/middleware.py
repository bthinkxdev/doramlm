"""Request correlation ids and security response headers."""

from __future__ import annotations

import contextvars
import logging
import re
import secrets
import uuid

from django.conf import settings

_request_id: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="-")
_SAFE_REQUEST_ID = re.compile(r"^[A-Za-z0-9-]{8,64}$")
_NO_STORE_PREFIXES = ("/portal/", "/dashboard/", "/api/", "/accounts/", "/checkout/", "/orders/", "/admin/")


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
                "https://connect.facebook.net https://cdnjs.cloudflare.com https://cdn.jsdelivr.net"
            )
        directives = [
            "default-src 'self'",
            f"script-src {script}",
            "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://cdnjs.cloudflare.com",
            "img-src 'self' data: blob: https:",
            "font-src 'self' data: https://cdn.jsdelivr.net https://cdnjs.cloudflare.com",
            "connect-src 'self' https://api.razorpay.com https://lumberjack.razorpay.com "
            # postalpincode.in: the checkout looks up post offices for a PIN code.
            "https://www.facebook.com https://cdnjs.cloudflare.com https://api.postalpincode.in",
            "frame-src 'self' https://api.razorpay.com https://checkout.razorpay.com "
            "https://www.youtube.com https://player.vimeo.com",
            "object-src 'none'",
            "base-uri 'self'",
            "form-action 'self' https://api.razorpay.com",
            "frame-ancestors 'none'",
        ]
        return "; ".join(directives)
