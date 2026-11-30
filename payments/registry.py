"""Payment method registry: checkout selects by string key only."""

from __future__ import annotations

from payments.adapters.base import PaymentGatewayAdapter
from payments.adapters.concrete import (
    CashOnDeliveryAdapter,
    RazorpayCardAdapter,
    RazorpayNetbankingAdapter,
    RazorpayUPIAdapter,
    RazorpayWalletAdapter,
)

PAYMENT_GATEWAYS: dict[str, PaymentGatewayAdapter] = {
    adapter.key: adapter
    for adapter in (
        RazorpayUPIAdapter(),
        RazorpayCardAdapter(),
        RazorpayNetbankingAdapter(),
        RazorpayWalletAdapter(),
        CashOnDeliveryAdapter(),
    )
}


def get_payment_adapter(*, gateway_key: str) -> PaymentGatewayAdapter:
    adapter = PAYMENT_GATEWAYS.get(gateway_key)
    if adapter is None:
        raise KeyError(f"Unknown payment gateway: {gateway_key}")
    return adapter


def available_gateways() -> dict[str, PaymentGatewayAdapter]:
    return {key: adapter for key, adapter in PAYMENT_GATEWAYS.items() if adapter.is_available()}
