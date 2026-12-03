"""
Django admin for the compensation tables.

Money, counters and history are read-only here because they are written only by the compensation
services, which keep them in step with the wallet ledger. A plan version is editable here only while it
is a draft or in testing, and its lifecycle fields (state, approver, legal reference) never are: they
change through the Compensation screens.

On a development or demonstration site (``COMPENSATION_UNLOCKED_FOR_TESTING``) nothing else is locked:
every table can be added to, edited and deleted, and any plan version can be edited. Editing money
tables by hand there leaves the wallet ledger unchanged, so ``reconcile`` can then report differences.
"""

from django.conf import settings
from django.contrib import admin

from compensation import models as m


class ReadOnlyAdmin(admin.ModelAdmin):
    """Browse and search only: no adding, changing or deleting."""

    list_per_page = 50
    show_full_result_count = False

    def has_add_permission(self, request) -> bool:
        return settings.COMPENSATION_UNLOCKED_FOR_TESTING

    def has_change_permission(self, request, obj=None) -> bool:
        return settings.COMPENSATION_UNLOCKED_FOR_TESTING

    def has_delete_permission(self, request, obj=None) -> bool:
        return settings.COMPENSATION_UNLOCKED_FOR_TESTING


class ReferralRuleInline(admin.TabularInline):
    model = m.ReferralRule
    extra = 0

    def _locked(self, obj) -> bool:
        return obj is not None and not obj.is_editable

    def has_add_permission(self, request, obj=None) -> bool:
        return not self._locked(obj)

    def has_change_permission(self, request, obj=None) -> bool:
        return not self._locked(obj)

    def has_delete_permission(self, request, obj=None) -> bool:
        return not self._locked(obj)


class RowRuleInline(ReferralRuleInline):
    model = m.RowRule


@admin.register(m.CompensationPlan)
class CompensationPlanAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "created_at")
    search_fields = ("code", "name")

    def has_delete_permission(self, request, obj=None) -> bool:
        return settings.COMPENSATION_UNLOCKED_FOR_TESTING


@admin.register(m.PlanVersion)
class PlanVersionAdmin(admin.ModelAdmin):
    list_display = (
        "__str__", "status", "joining_enabled", "pair_enabled", "referral_enabled", "referral_settlement",
        "effective_from", "approved_by",
    )
    list_filter = ("status", "joining_enabled", "pair_enabled", "referral_enabled", "binary_enabled", "rows_enabled")
    search_fields = ("plan__code", "plan__name", "legal_approval_reference")
    inlines = [ReferralRuleInline, RowRuleInline]
    # Lifecycle fields are changed only by submitting, approving and activating on the Compensation screens.
    readonly_fields = (
        "plan", "number", "status", "effective_from", "effective_to", "legal_approval_reference",
        "created_by", "approved_by", "approved_at", "activated_at",
    )

    def has_add_permission(self, request) -> bool:
        return False

    def has_delete_permission(self, request, obj=None) -> bool:
        return settings.COMPENSATION_UNLOCKED_FOR_TESTING

    def has_change_permission(self, request, obj=None) -> bool:
        return super().has_change_permission(request, obj) and (obj is None or obj.is_editable)

    def get_readonly_fields(self, request, obj=None):
        if obj is not None and not obj.is_editable:
            return [field.name for field in self.model._meta.fields]
        return super().get_readonly_fields(request, obj)


@admin.register(m.ProductCompensation)
class ProductCompensationAdmin(admin.ModelAdmin):
    list_display = ("product", "referral_eligible", "commissionable_bps", "binary_eligible", "pv", "token_redeemable")
    list_filter = ("referral_eligible", "binary_eligible", "token_redeemable")
    search_fields = ("product__name", "product__sku")
    raw_id_fields = ("product",)


@admin.register(m.Commission)
class CommissionAdmin(ReadOnlyAdmin):
    list_display = ("id", "beneficiary", "kind", "level", "amount_paise", "reversed_paise", "status", "available_at", "created_at")
    list_filter = ("kind", "status", "version")
    search_fields = ("beneficiary__member_id", "beneficiary__full_name", "order__order_number", "source_member__member_id")
    date_hierarchy = "created_at"
    list_select_related = ("beneficiary", "version")


@admin.register(m.CommissionRun)
class CommissionRunAdmin(ReadOnlyAdmin):
    list_display = ("id", "order", "version", "commissionable_paise", "pv", "note", "created_at")
    search_fields = ("order__order_number",)
    list_select_related = ("order", "version")


@admin.register(m.PairSettlement)
class PairSettlementAdmin(ReadOnlyAdmin):
    list_display = ("id", "member", "week_key", "pairs", "amount_paise", "created_at")
    list_filter = ("week_key",)
    search_fields = ("member__member_id", "member__full_name")
    list_select_related = ("member",)


@admin.register(m.PairCompletion)
class PairCompletionAdmin(ReadOnlyAdmin):
    list_display = ("id", "member", "row", "pair_number", "trigger_member", "rate_paise", "status", "completed_at")
    list_filter = ("status", "row")
    search_fields = ("member__member_id", "trigger_member__member_id")
    list_select_related = ("member", "trigger_member")


@admin.register(m.PairCounter)
class PairCounterAdmin(ReadOnlyAdmin):
    list_display = ("member", "row", "left", "right")
    list_filter = ("row",)
    search_fields = ("member__member_id", "member__full_name")
    list_select_related = ("member",)


@admin.register(m.PairCredit)
class PairCreditAdmin(ReadOnlyAdmin):
    list_display = ("member", "created_at")
    search_fields = ("member__member_id", "member__full_name")
    list_select_related = ("member",)


@admin.register(m.PurchaseActivation)
class PurchaseActivationAdmin(ReadOnlyAdmin):
    list_display = ("member", "order", "net_paise", "created_at")
    search_fields = ("member__member_id", "order__order_number")
    list_select_related = ("member", "order")


@admin.register(m.OrderAttribution)
class OrderAttributionAdmin(ReadOnlyAdmin):
    list_display = ("order", "member", "kind", "created_at")
    list_filter = ("kind",)
    search_fields = ("order__order_number", "member__member_id")
    list_select_related = ("order", "member")


@admin.register(m.RowProgress)
class RowProgressAdmin(ReadOnlyAdmin):
    list_display = ("member", "version", "row_number", "required", "occupied", "qualified", "completed_at")
    search_fields = ("member__member_id",)
    list_select_related = ("member", "version")


@admin.register(m.RowEntitlement)
class RowEntitlementAdmin(ReadOnlyAdmin):
    list_display = ("member", "row_number", "version", "reward_type", "reward_amount", "status")
    list_filter = ("status", "reward_type")
    search_fields = ("member__member_id",)
    list_select_related = ("member", "version")


# The remaining tables are history and working data for the older binary and row features.
for model in (
    m.ReferralRule, m.RowRule, m.OrderLineCompensation, m.BinaryAccount, m.BinaryMatch, m.BinaryVolumeEntry,
    m.BinaryAllocation, m.PersonalVolumeEntry, m.RowEvent, m.CommissionReversal,
):
    admin.site.register(model, type(f"{model.__name__}Admin", (ReadOnlyAdmin,), {}))
