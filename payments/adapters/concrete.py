"""Payment methods offered at checkout."""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any

from core.money import to_paise
from payments import razorpay
from payments.adapters.base import PaymentGatewayAdapter, PaymentIntentResult


class CashOnDeliveryAdapter(PaymentGatewayAdapter):
    """Money is collected by the courier and recorded by an administrator."""

    key = "cod"
    display_name = "Cash on Delivery"
    is_async = False

    def is_available(self) -> bool:
        return True

    def create_payment_intent(
        self, *, amount: Decimal, currency: str, metadata: dict[str, Any]
    ) -> PaymentIntentResult:
        return PaymentIntentResult(intent_id=f"cod_{uuid.uuid4().hex[:20]}")


class RazorpayAdapter(PaymentGatewayAdapter):
    """Razorpay Standard Checkout; confirmation always comes from the server side."""

    key = "razorpay"
    display_name = "Online payment"
    is_async = True

    def is_available(self) -> bool:
        return razorpay.is_configured()

    def create_payment_intent(
        self, *, amount: Decimal, currency: str, metadata: dict[str, Any]
    ) -> PaymentIntentResult:
        order = razorpay.create_order(
            amount_paise=to_paise(amount),
            currency=currency,
            receipt=f"ord_{metadata.get('order_id', '')}",
            notes={
                "order_id": str(metadata.get("order_id", "")),
                "order_number": str(metadata.get("order_number", "")),
            },
        )
        return PaymentIntentResult(
            intent_id=order["id"], requires_webhook=True, metadata={"razorpay_order_id": order["id"]}
        )


class RazorpayUPIAdapter(RazorpayAdapter):
    key = "razorpay_upi"
    display_name = "UPI"


class RazorpayCardAdapter(RazorpayAdapter):
    key = "razorpay_card"
    display_name = "Credit/Debit Card"


class RazorpayNetbankingAdapter(RazorpayAdapter):
    key = "razorpay_netbanking"
    display_name = "Net Banking"


class RazorpayWalletAdapter(RazorpayAdapter):
    key = "razorpay_wallet"
    display_name = "Wallet"
