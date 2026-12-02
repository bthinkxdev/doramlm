"""Django admin registrations for the core app."""

from __future__ import annotations

from django import forms
from django.contrib import admin, messages

from core.forms import CurrencyAdminForm
from core.models import Currency, SiteSettings, State


@admin.register(Currency)
class CurrencyAdmin(admin.ModelAdmin):
    """Admin interface for storefront currencies."""

    form = CurrencyAdminForm
    list_display = ("code", "symbol", "exchange_rate_to_base", "is_default", "updated_at")
    list_filter = ("is_default",)
    search_fields = ("code", "symbol")
    ordering = ("code",)


class SiteSettingsAdminForm(forms.ModelForm):
    """The saved access token is write-only: it is never sent back to the browser."""

    class Meta:
        model = SiteSettings
        # The payment keys are no longer read and are not shown; see the action below.
        exclude = ("razorpay_key_id", "razorpay_key_secret")
        widgets = {"meta_capi_access_token": forms.PasswordInput(render_value=False, attrs={"autocomplete": "off"})}

    def clean_meta_capi_access_token(self):
        return self.cleaned_data.get("meta_capi_access_token") or self.instance.meta_capi_access_token


@admin.register(SiteSettings)
class SiteSettingsAdmin(admin.ModelAdmin):
    """Singleton site settings — only one row (pk=1)."""

    form = SiteSettingsAdminForm
    actions = ["remove_stored_payment_keys"]

    def has_add_permission(self, request) -> bool:
        return not SiteSettings.objects.exists()

    def has_delete_permission(self, request, obj=None) -> bool:
        return False

    @admin.action(description="Remove the old payment keys stored in the database", permissions=["change"])
    def remove_stored_payment_keys(self, request, queryset):
        from audit import services as audit

        queryset.update(razorpay_key_id="", razorpay_key_secret="")
        audit.record(action="settings.stored_payment_keys_removed", request=request)
        self.message_user(
            request,
            "The stored keys were removed. Payments use RAZORPAY_KEY_ID and RAZORPAY_KEY_SECRET from the environment.",
            messages.SUCCESS,
        )


@admin.register(State)
class StateAdmin(admin.ModelAdmin):
    """Admin interface for delivery states/provinces."""

    list_display = ("name", "is_active", "created_at")
    list_filter = ("is_active",)
    search_fields = ("name",)
    ordering = ("name",)
