"""Payment method interface used by checkout."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any


@dataclass
class PaymentIntentResult:
    intent_id: str
    metadata: dict[str, Any] = field(default_factory=dict)
    requires_webhook: bool = False


class PaymentGatewayAdapter(ABC):
    """Checkout selects an adapter by registry key and never imports concrete classes."""

    key: str = ""
    display_name: str = ""
    is_async: bool = False

    @abstractmethod
    def is_available(self) -> bool:
        """False when the method cannot be offered (for example, missing credentials)."""

    @abstractmethod
    def create_payment_intent(
        self, *, amount: Decimal, currency: str, metadata: dict[str, Any]
    ) -> PaymentIntentResult:
        """Create the provider-side object the customer will pay against."""
