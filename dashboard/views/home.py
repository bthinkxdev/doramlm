"""The dashboard landing screen, and the online store's own overview."""

from __future__ import annotations

from django.db.models import Sum
from django.http import HttpRequest, HttpResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET

from core.models import Currency
from core.money import format_inr
from dashboard import selectors
from dashboard.access import admin_permissions, dashboard_required
from dashboard.metrics import platform_summary
from events.models import OutboxEvent
from members.models import KycSubmission, Member
from payouts.models import OPEN_STATUSES, BankAccount, PayoutRequest
from reports.models import DailySalesReport
from reports.selectors import get_admin_dashboard_summary, get_live_today_sales_report
from returns.models import ReturnRequest, ReturnStatus
from support.models import SupportTicket, TicketStatus

# (permission, title, what it is for, URL name, icon)
_SHORTCUTS = (
    ("members_view", "Members", "Find, register and manage members", "dashboard:member-list", "ti-users"),
    ("members_view", "Binary tree", "See placements and team sizes", "dashboard:network-tree", "ti-binary-tree"),
    ("compensation_view", "Compensation", "Plans, earnings and processing", "dashboard:plan-list", "ti-percentage"),
    ("wallets_view", "Wallets and ledger", "Balances, adjustments and checks", "dashboard:wallets", "ti-wallet"),
    ("payouts_review", "Withdrawals", "Approve and settle payouts", "dashboard:payout-list", "ti-building-bank"),
    ("settings_manage", "Settings", "Name, logo, contacts and delivery", "dashboard:settings", "ti-settings"),
)


def _waiting(held: set[str]) -> list[dict]:
    """Work that needs a person, limited to what this person is allowed to act on."""
    queues = (
        ("kyc_review", "Identity documents to check", KycSubmission.objects.filter(status="pending"), "dashboard:checks"),
        ("kyc_review", "Bank accounts to check", BankAccount.objects.filter(status="pending"), "dashboard:checks"),
        ("payouts_review", "Open withdrawals", PayoutRequest.objects.filter(status__in=OPEN_STATUSES), "dashboard:payout-list"),
        ("support_manage", "Support requests to answer", SupportTicket.objects.filter(status=TicketStatus.OPEN), "dashboard:ticket-list"),
        ("orders_manage", "Return requests", ReturnRequest.objects.filter(status=ReturnStatus.REQUESTED), "dashboard:return-list"),
        ("system_manage", "Failed background work", OutboxEvent.objects.filter(status="dead"), "dashboard:system-events"),
    )
    items = [
        {"label": label, "count": queryset.count(), "url": reverse(url)}
        for permission, label, queryset, url in queues
        if permission in held
    ]
    return [item for item in items if item["count"]]


def _network_figures() -> list[tuple[str, object]]:
    data = platform_summary()
    return [
        ("Members", data["members_total"]),
        ("Activated members", data["members_activated"]),
        ("Sales received", format_inr(data["sales_revenue_paise"])),
        (
            "Commissions earned",
            format_inr(
                data["referral_commissions_paise"] + data["binary_commissions_paise"] + data["row_rewards_paise"]
            ),
        ),
        ("Wallet balances owed", format_inr(data["liability_available_paise"] + data["liability_pending_paise"])),
        ("Open withdrawals", format_inr(data["withdrawals_open_paise"])),
    ]


@dashboard_required
@require_GET
def home_view(request: HttpRequest) -> HttpResponse:
    """The landing screen: the network at a glance, work waiting, and the way into the store."""
    held = admin_permissions(request.user)
    shortcuts = [
        {"title": title, "text": text, "url": reverse(url), "icon": icon}
        for permission, title, text, url, icon in _SHORTCUTS
        if permission in held
    ]
    return render(
        request,
        "dashboard/home.html",
        {
            "nav_section": "home",
            "page_title": "Dashboard",
            "figures": _network_figures() if "reports_view" in held else [],
            "waiting": _waiting(held),
            "shortcuts": shortcuts,
            "today": get_admin_dashboard_summary() if "reports_view" in held else None,
            "needs_root_member": "members_view" in held and not Member.objects.filter(is_root=True).exists(),
        },
    )


def _pct_delta(current, previous) -> float | None:
    """Percentage change of ``current`` vs ``previous`` (None when incomparable)."""
    current = float(current or 0)
    previous = float(previous or 0)
    if previous == 0:
        return 100.0 if current > 0 else None
    return round((current - previous) / previous * 100, 1)


@dashboard_required(permission="reports_view")
@require_GET
def store_home_view(request: HttpRequest) -> HttpResponse:
    """Online store overview with live KPIs, charts and lists."""
    summary = get_admin_dashboard_summary()
    sales_series = selectors.get_sales_series(days=14)
    customer_period = selectors.resolve_customer_period(request.GET.get("period"))
    customer_split = selectors.get_customer_split(customer_period)
    counts = selectors.get_dashboard_counts(customer_period)

    today = timezone.localdate()
    totals = DailySalesReport.objects.exclude(report_date=today).aggregate(
        revenue=Sum("revenue"),
        orders=Sum("order_count"),
    )
    live_today = get_live_today_sales_report()

    total_revenue = (totals["revenue"] or 0) + (live_today.revenue or 0)
    total_orders = (totals["orders"] or 0) + (live_today.order_count or 0)
    avg_order_value = (float(total_revenue) / total_orders) if total_orders else 0

    default_currency = Currency.objects.filter(is_default=True).first()

    context = {
        "nav_section": "store",
        "page_title": "Online store",
        "currency_symbol": default_currency.symbol if default_currency else "",
        "summary": summary,
        "counts": counts,
        "revenue_delta": _pct_delta(summary["today_revenue"], summary["yesterday_revenue"]),
        "order_delta": _pct_delta(summary["today_order_count"], summary["yesterday_order_count"]),
        "total_revenue": total_revenue,
        "total_orders": total_orders,
        "avg_order_value": avg_order_value,
        "top_products": selectors.get_top_products(limit=5),
        "low_stock": selectors.get_low_stock_products(limit=5),
        "recent_orders": selectors.get_recent_orders(limit=6),
        "sales_series": sales_series,
        "customer_split": customer_split,
        "customer_period": customer_period,
        "customer_period_label": selectors.CUSTOMER_PERIOD_LABELS[customer_period],
        "customer_periods": [
            {"key": key, "label": label, "active": key == customer_period}
            for key, label in selectors.CUSTOMER_PERIOD_LABELS.items()
        ],
    }
    return render(request, "dashboard/store_home.html", context)
