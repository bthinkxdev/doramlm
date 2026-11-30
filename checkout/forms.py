"""Django forms for the checkout app."""

from __future__ import annotations

from django import forms


class CheckoutAddressForm(forms.Form):
    """Select delivery address for checkout."""

    address_id = forms.IntegerField(required=False)


class CheckoutDeliveryForm(forms.Form):
    """Delivery date selection."""

    delivery_date = forms.DateField(required=False)


class CheckoutPaymentForm(forms.Form):
    """Payment gateway selection."""

    gateway_key = forms.CharField(max_length=40)

    def clean_gateway_key(self):
        from payments.registry import available_gateways

        key = self.cleaned_data["gateway_key"]
        if key not in available_gateways():
            raise forms.ValidationError("That payment method is not available.")
        return key
    idempotency_key = forms.CharField(max_length=64)

