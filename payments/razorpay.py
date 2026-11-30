"""
Thin server-side Razorpay client. Credentials come only from the environment.

Every function either returns what the provider confirmed or raises ``GatewayError``;
ambiguity is never reported as success.
"""

from __future__ import annotations

import hashlib
import hmac
from typing import Any

import requests
from django.conf import settings

from core.exceptions import BusinessError

API_ROOT = "https://api.razorpay.com/v1"
TIMEOUT_SECONDS = 10


class GatewayError(BusinessError):
    code = "gateway_error"


def is_configured() -> bool:
    return bool(settings.RAZORPAY_KEY_ID and settings.RAZORPAY_KEY_SECRET)


def public_key_id() -> str:
    return settings.RAZORPAY_KEY_ID


def _call(method: str, path: str, **kwargs) -> dict[str, Any]:
    if not is_configured():
        raise GatewayError("Online payment is not configured.", code="gateway_not_configured")
    try:
        response = requests.request(
            method,
            f"{API_ROOT}{path}",
            auth=(settings.RAZORPAY_KEY_ID, settings.RAZORPAY_KEY_SECRET),
            timeout=TIMEOUT_SECONDS,
            **kwargs,
        )
    except requests.RequestException as exc:
        raise GatewayError("The payment provider could not be reached. Please try again.") from exc
    try:
        data = response.json()
    except ValueError as exc:
        raise GatewayError("The payment provider returned an unreadable response.") from exc
    if response.status_code not in (200, 201):
        description = (data.get("error") or {}).get("description", "") if isinstance(data, dict) else ""
        raise GatewayError(f"The payment provider rejected the request. {description}".strip())
    return data


def create_order(*, amount_paise: int, currency: str, receipt: str, notes: dict[str, str]) -> dict[str, Any]:
    data = _call(
        "POST",
        "/orders",
        json={"amount": amount_paise, "currency": currency, "receipt": receipt[:40], "notes": notes},
    )
    if not str(data.get("id", "")).startswith("order_"):
        raise GatewayError("The payment provider did not return an order.")
    return data


def fetch_payment(payment_id: str) -> dict[str, Any]:
    return _call("GET", f"/payments/{_safe_id(payment_id)}")


def fetch_order_payments(order_id: str) -> list[dict[str, Any]]:
    return _call("GET", f"/orders/{_safe_id(order_id)}/payments").get("items", [])


def capture(payment_id: str, *, amount_paise: int, currency: str) -> dict[str, Any]:
    return _call(
        "POST", f"/payments/{_safe_id(payment_id)}/capture", json={"amount": amount_paise, "currency": currency}
    )


def create_refund(payment_id: str, *, amount_paise: int, receipt: str) -> dict[str, Any]:
    data = _call(
        "POST",
        f"/payments/{_safe_id(payment_id)}/refund",
        json={"amount": amount_paise, "receipt": receipt[:40], "notes": {"reference": receipt}},
    )
    if not str(data.get("id", "")).startswith("rfnd_"):
        raise GatewayError("The payment provider did not confirm the refund.")
    return data


def fetch_refunds(payment_id: str) -> list[dict[str, Any]]:
    return _call("GET", f"/payments/{_safe_id(payment_id)}/refunds").get("items", [])


def _safe_id(value: str) -> str:
    """Identifiers go into URLs, so only the provider's alphabet is accepted."""
    if not value or not all(ch.isalnum() or ch == "_" for ch in value):
        raise GatewayError("Invalid payment reference.")
    return value


def _matches(secret: str, message: bytes, signature: str) -> bool:
    if not secret or not signature:
        return False
    expected = hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.encode(), signature.encode())


def verify_checkout_signature(*, order_id: str, payment_id: str, signature: str) -> bool:
    """Signature returned to the browser. Fails closed when no secret is configured."""
    if not order_id or not payment_id:
        return False
    return _matches(settings.RAZORPAY_KEY_SECRET, f"{order_id}|{payment_id}".encode(), signature)


def verify_webhook_signature(*, payload: bytes, signature: str) -> bool:
    """Must be computed over the raw request body exactly as received."""
    return _matches(settings.RAZORPAY_WEBHOOK_SECRET, payload, signature)
