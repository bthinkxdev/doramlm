"""URL routing for the admin dashboard."""

from __future__ import annotations

from django.urls import path

from dashboard.views import (
    auth,
    catalog,
    cms,
    compensation,
    customers,
    finance,
    home,
    marketing,
    misc,
    network,
    orders,
    reports,
    returns,
    system,
)

app_name = "dashboard"


def _crud(basename, list_v, create_v, update_v, delete_v):
    """Return the four standard CRUD url patterns for an entity."""
    return [
        path(f"{basename}/", list_v.as_view(), name=f"{basename}-list"),
        path(f"{basename}/create/", create_v.as_view(), name=f"{basename}-create"),
        path(f"{basename}/<int:pk>/edit/", update_v.as_view(), name=f"{basename}-update"),
        path(f"{basename}/<int:pk>/delete/", delete_v.as_view(), name=f"{basename}-delete"),
    ]


urlpatterns = [
    path("login/", auth.login_view, name="login"),
    path("logout/", auth.logout_view, name="logout"),
    path("", home.home_view, name="home"),
    path("store/", home.store_home_view, name="store-home"),
    path("orders/", orders.order_list, name="order-list"),
    path("orders/<int:pk>/", orders.order_detail, name="order-detail"),
    path("orders/<int:pk>/invoice/", orders.order_invoice_detail, name="order-invoice"),
    path("orders/bulk-invoice/", orders.order_bulk_invoice_detail, name="order-bulk-invoice"),
    path("orders/<int:pk>/transition/", orders.order_transition, name="order-transition"),
    path("orders/<int:pk>/tracking-update/", orders.order_tracking_update, name="order-tracking-update"),
    path("orders/<int:pk>/address/", orders.order_address_update, name="order-address-update"),
    path("returns/", returns.return_list, name="return-list"),
    path("returns/<int:pk>/", returns.return_detail, name="return-detail"),
    path("returns/<int:pk>/<str:action>/", returns.return_action, name="return-action"),
    path("reports/", reports.reports_view, name="reports"),
    path("reports/export/", reports.reports_export_csv, name="reports-export"),
    path("reports/recompute/", reports.reports_recompute, name="reports-recompute"),
    path("product/", catalog.ProductListView.as_view(), name="product-list"),
    path("product/create/", catalog.product_create, name="product-create"),
    path("product/<int:pk>/edit/", catalog.product_update, name="product-update"),
    path("product/<int:pk>/home-toggle/", catalog.product_home_toggle, name="product-home-toggle"),
    path("product/<int:pk>/delete/", catalog.ProductDeleteView.as_view(), name="product-delete"),
    path("review/", catalog.ReviewListView.as_view(), name="review-list"),
    path("review/<int:pk>/edit/", catalog.ReviewUpdateView.as_view(), name="review-update"),
    path("review/<int:pk>/delete/", catalog.ReviewDeleteView.as_view(), name="review-delete"),
    path("customer/", customers.CustomerListView.as_view(), name="customer-list"),
    path("customer/<int:pk>/", customers.customer_detail, name="customer-detail"),
    path("customer/<int:pk>/edit/", customers.CustomerUpdateView.as_view(), name="customer-update"),

    path("inquiry/", customers.ContactInquiryListView.as_view(), name="inquiry-list"),
    path("inquiry/<int:pk>/", customers.inquiry_detail, name="inquiry-detail"),
    path("inquiry/<int:pk>/delete/", customers.ContactInquiryDeleteView.as_view(), name="inquiry-delete"),
    path("settings/", misc.settings_view, name="settings"),
    path("payment/", misc.payment_list, name="payment-list"),
]

urlpatterns += _crud(
    "category",
    catalog.CategoryListView,
    catalog.CategoryCreateView,
    catalog.CategoryUpdateView,
    catalog.CategoryDeleteView,
)

urlpatterns += _crud(
    "brand",
    catalog.BrandListView,
    catalog.BrandCreateView,
    catalog.BrandUpdateView,
    catalog.BrandDeleteView,
)

urlpatterns += _crud(
    "sizechart",
    catalog.SizeChartListView,
    catalog.SizeChartCreateView,
    catalog.SizeChartUpdateView,
    catalog.SizeChartDeleteView,
)

urlpatterns += _crud(
    "coupon",
    marketing.CouponListView,
    marketing.CouponCreateView,
    marketing.CouponUpdateView,
    marketing.CouponDeleteView,
)

urlpatterns += _crud(
    "flashsale",
    marketing.FlashSaleListView,
    marketing.FlashSaleCreateView,
    marketing.FlashSaleUpdateView,
    marketing.FlashSaleDeleteView,
)
urlpatterns += _crud(
    "newsletter",
    marketing.NewsletterListView,
    marketing.NewsletterCreateView,
    marketing.NewsletterUpdateView,
    marketing.NewsletterDeleteView,
)
urlpatterns += _crud(
    "homepagesection",
    cms.HomepageSectionListView,
    cms.HomepageSectionCreateView,
    cms.HomepageSectionUpdateView,
    cms.HomepageSectionDeleteView,
)
urlpatterns += _crud(
    "heroslide",
    cms.HeroSlideListView,
    cms.HeroSlideCreateView,
    cms.HeroSlideUpdateView,
    cms.HeroSlideDeleteView,
)
urlpatterns += _crud(
    "blogpost",
    cms.BlogPostListView,
    cms.BlogPostCreateView,
    cms.BlogPostUpdateView,
    cms.BlogPostDeleteView,
)
urlpatterns += _crud(
    "page",
    cms.PageListView,
    cms.PageCreateView,
    cms.PageUpdateView,
    cms.PageDeleteView,
)
urlpatterns += _crud(
    "faq",
    cms.FAQItemListView,
    cms.FAQItemCreateView,
    cms.FAQItemUpdateView,
    cms.FAQItemDeleteView,
)
urlpatterns += _crud(
    "policy",
    cms.PolicyDocumentListView,
    cms.PolicyDocumentCreateView,
    cms.PolicyDocumentUpdateView,
    cms.PolicyDocumentDeleteView,
)

urlpatterns += [
    path("business/", system.business_overview, name="business"),
    path("members/", network.member_list, name="member-list"),
    path("members/register/", network.member_register, name="member-register"),
    path("members/slots/", network.member_slots, name="member-slots"),
    path("members/export/", network.member_export, name="member-export"),
    path("members/<int:pk>/", network.member_detail, name="member-detail"),
    path("members/<int:pk>/action/", network.member_action, name="member-action"),
    path("network/tree/", network.network_tree, name="network-tree"),
    path("network/referrals/", network.member_referrals, name="member-referrals"),
    path("network/history/", network.placement_history, name="placement-history"),
    path("checks/", network.checks, name="checks"),
    path("checks/identity/<int:pk>/", network.kyc_review, name="kyc-review"),
    path("checks/identity/<int:pk>/document/", network.kyc_document, name="kyc-document"),
    path("checks/bank/<int:pk>/", network.bank_review, name="bank-review"),
    path("compensation/", compensation.plan_list, name="plan-list"),
    path("compensation/create/", compensation.plan_create, name="plan-create"),
    path("compensation/versions/<int:pk>/", compensation.plan_version, name="plan-version"),
    path("compensation/versions/<int:pk>/action/", compensation.plan_version_action, name="plan-version-action"),
    path("compensation/products/", compensation.product_compensation, name="product-compensation"),
    path("compensation/products/save/", compensation.product_compensation_save, name="product-compensation-save"),
    path("compensation/earnings/", compensation.commissions, name="commissions"),
    path("compensation/earnings/export/", compensation.commission_export, name="commission-export"),
    path("compensation/process/", compensation.compensation_process, name="compensation-process"),
    path("wallets/", finance.wallets, name="wallets"),
    path("wallets/adjustments/<int:pk>/", finance.adjustment_decide, name="adjustment-decide"),
    path("wallets/reconciliation/", finance.reconciliation, name="reconciliation"),
    path("wallets/token-policy/", finance.token_policy, name="token-policy"),
    path("withdrawals/", finance.payout_list, name="payout-list"),
    path("withdrawals/export/", finance.payout_export, name="payout-export"),
    path("withdrawals/settings/", finance.payout_settings, name="payout-settings"),
    path("withdrawals/<int:pk>/", finance.payout_detail, name="payout-detail"),
    path("withdrawals/<int:pk>/action/", finance.payout_action, name="payout-action"),
    path("withdrawals/<int:pk>/proof/", finance.payout_proof, name="payout-proof"),
    path("orders/<int:pk>/money/", finance.order_money, name="order-money"),
    path("orders/<int:pk>/money/action/", finance.order_money_action, name="order-money-action"),
    path("support/", system.ticket_list, name="ticket-list"),
    path("support/<int:pk>/", system.ticket_detail, name="ticket-detail"),
    path("support/announce/", system.announce, name="announce"),
    path("audit/", system.audit_log, name="audit-log"),
    path("system/events/", system.system_events, name="system-events"),
    path("system/events/action/", system.system_events_action, name="system-events-action"),
    path("staff/", system.staff_list, name="staff-list"),
    path("staff/create/", system.staff_create, name="staff-create"),
    path("staff/<int:pk>/", system.staff_detail, name="staff-detail"),
    path("staff/<int:pk>/action/", system.staff_action, name="staff-action"),
]
