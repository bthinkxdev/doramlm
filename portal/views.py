"""Member portal pages. Every query is scoped to the signed-in member."""

from __future__ import annotations

import functools
import uuid

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET

from compensation.models import CommissionKind, RowEntitlement, RowEvent, RowProgress
from compensation.selectors import (
    active_version,
    commissions_for,
    joining_summary,
    pair_summary,
    commission_status,
    purchase_summary,
    repurchase_summary,
)
from core.csv_export import csv_response
from core.money import from_paise
from core.services import get_site_settings
from ledger import selectors as cash
from ledger.models import EntryType
from members import services as members
from members.models import KycDocumentType, Member
from network import selectors as network
from notifications.models import Notification
from orders.models import Order
from payouts import services as payouts
from payouts.models import PayoutRequest
from portal import referrals as referral_levels
from support.models import SupportTicket, TicketCategory
from tokens import selectors as token_selectors

REFERRAL_SESSION_KEY = "referral_code"


def member_page(view):
    """Require a signed-in, non-terminated member and pass it to the view."""

    @functools.wraps(view)
    @login_required
    @never_cache
    @ensure_csrf_cookie
    def wrapper(request: HttpRequest, *args, **kwargs) -> HttpResponse:
        member = Member.objects.select_related("sponsor_node__sponsor").filter(user=request.user).first()
        if member is None:
            return redirect("portal:join")
        if member.status == "terminated":
            raise Http404("This membership is closed.")
        request.member = member
        return view(request, member, *args, **kwargs)

    return wrapper


def _page(request, queryset, size: int = 20):
    return Paginator(queryset, size).get_page(request.GET.get("page"))


def _render(request, template: str, section: str, context: dict) -> HttpResponse:
    context["section"] = section
    context["unread_count"] = Notification.objects.filter(user=request.user, is_read=False).count()
    return render(request, f"portal/{template}.html", context)


def referral_link(member: Member) -> str:
    return settings.SITE_URL + reverse("referral", args=[member.referral_code])


def _income(member) -> dict:
    """Everything the member's pages show about activation, purchases and the three kinds of income."""
    version = active_version()
    return {
        "activation_minimum": get_site_settings().member_activation_min_amount,
        "purchases": purchase_summary(member),
        "cash": cash.wallet_summary(member),
        "earnings": cash.earnings_by_type(member),
        "pairs": pair_summary(member, version),
        "joining": joining_summary(member),
        "repurchase": repurchase_summary(member),
        "plan": version,
    }


def _rows(member) -> tuple:
    version = active_version()
    if version is None or not version.rows_enabled:
        return None, []
    stored = {p.row_number: p for p in RowProgress.objects.filter(member=member, version=version)}
    granted = {
        e.row_number: e
        for e in RowEntitlement.objects.filter(member=member, status="granted").select_related("commission")
    }
    rows = []
    for rule in version.row_rules.all():
        progress = stored.get(rule.row_number)
        required = rule.required_positions
        occupied = progress.occupied if progress else 0
        qualified = progress.qualified if progress else 0
        rows.append(
            {
                "rule": rule,
                "required": required,
                "occupied": occupied,
                "qualified": qualified,
                "ineligible": max(occupied - qualified, 0),
                "missing": max(required - occupied, 0),
                "percent": min(qualified * 100 // required, 100),
                "completed_at": progress.completed_at if progress else None,
                "entitlement": granted.get(rule.row_number),
            }
        )
    return version, rows


@member_page
@require_GET
def home(request, member):
    version, rows = _rows(member)
    next_row = next((row for row in rows if not row["completed_at"]), rows[-1] if rows else None)
    return _render(
        request,
        "home",
        "home",
        {
            "member_record": member,
            "referral_link": referral_link(member),
            "activation_minimum": get_site_settings().member_activation_min_amount,
            "cash": cash.wallet_summary(member),
            "earnings": cash.earnings_by_type(member),
            "tokens": token_selectors.summary(member),
            "team": network.team_counts(member),
            "directs": network.sponsor_team(member, level=1).count(),
            "plan": version,
            "next_row": next_row,
            "recent_commissions": commissions_for(member)[:5],
            "recent_payouts": PayoutRequest.objects.filter(member=member)[:3],
            "recent_orders": Order.objects.filter(customer_profile__user=member.user).order_by("-created_at")[:3],
            "notices": Notification.objects.filter(user=member.user, is_read=False)[:4],
        },
    )


@member_page
@require_GET
def network_view(request, member):
    level = request.GET.get("level", "")
    activated = request.GET.get("activated", "")
    search = request.GET.get("q", "").strip()
    queryset = network.sponsor_team(member, level=int(level) if level.isdigit() and int(level) else None)
    if activated in ("yes", "no"):
        queryset = queryset.filter(member__activated_at__isnull=activated == "no")
    if search:
        queryset = queryset.filter(member__member_id__iexact=search)
    base = member.sponsor_node.depth
    page = _page(request, queryset)
    team = [
        {
            "member": node.member,
            "member_id": node.member.member_id,
            "name": network.display_name(node.member.full_name),
            "level": node.depth - base,
            "activated": node.member.activated_at is not None,
            "status": node.member.get_status_display(),
            "sponsor": node.sponsor.member_id,
            "registered": node.created_at,
        }
        for node in page.object_list
    ]
    sponsor = member.sponsor_node.sponsor
    return _render(
        request,
        "network",
        "network",
        {
            "referral_link": referral_link(member),
            "own_code": member.referral_code,
            "slots_url": reverse("api:placement-slots"),
            "agreement_version": settings.MEMBER_AGREEMENT_VERSION,
            "sponsor": {"member_id": sponsor.member_id, "name": network.display_name(sponsor.full_name)} if sponsor else None,
            "levels": network.sponsor_level_counts(member),
            "team": team,
            "page_obj": page,
            "filters": {"level": level, "activated": activated, "q": search},
        },
    )


@member_page
@require_GET
def referrals(request, member):
    """The member's referrals, one tab per level plus all of them, with what each person has earned the member."""
    data = referral_levels.build(
        member, referral_levels.parse_level(request.GET.get("level", "")), page_number=request.GET.get("page")
    )
    income = _income(member)
    return _render(
        request,
        "referrals",
        "referrals",
        {
            "ref": data,
            "joining": income["joining"],
            "repurchase": income["repurchase"],
            "plan": income["plan"],
            "activation_minimum": income["activation_minimum"],
        },
    )


@member_page
@require_GET
def network_export(request, member):
    base = member.sponsor_node.depth
    rows = (
        [
            node.member.member_id,
            network.display_name(node.member.full_name),
            node.depth - base,
            "yes" if node.member.activated_at else "no",
            node.member.get_status_display(),
            node.created_at.date().isoformat(),
        ]
        for node in network.sponsor_team(member).iterator()
    )
    return csv_response("my-team.csv", ["Member ID", "Name", "Level", "Activated", "Status", "Registered"], rows)


@member_page
@require_GET
def tree(request, member):
    return _render(request, "tree", "tree", {"member_record": member, "team": network.team_counts(member)})


@member_page
@require_GET
def rows_view(request, member):
    version, rows = _rows(member)
    history = RowEvent.objects.filter(member=member).select_related("version__plan")[:30]
    return _render(request, "rows", "rows", {"plan": version, "rows": rows, "history": history})


@member_page
@require_GET
def earnings(request, member):
    kind = request.GET.get("kind", "")
    queryset = commissions_for(member)
    if kind in CommissionKind.values:
        queryset = queryset.filter(kind=kind)
    by_type = cash.earnings_by_type(member)
    totals = [(EntryType(key).label, value) for key, value in by_type.items()]
    return _render(
        request, "earnings", "earnings", {"page_obj": _page(request, queryset), "kind": kind, "totals": totals}
    )


@member_page
@require_GET
def earnings_export(request, member):
    rows = (
        [
            c.created_at.date().isoformat(),
            c.get_kind_display(),
            c.level or "",
            c.order.order_number if c.order else "",
            from_paise(c.base_paise),
            f"{c.rate_bps / 100:g}",
            from_paise(c.amount_paise),
            from_paise(c.reversed_paise),
            c.get_status_display(),
            str(c.version),
        ]
        for c in commissions_for(member).iterator(chunk_size=500)
    )
    header = ["Date", "Type", "Level", "Order", "Base (INR)", "Rate %", "Amount (INR)", "Reversed (INR)", "Status", "Plan"]
    return csv_response("my-earnings.csv", header, rows)


@member_page
@require_GET
def wallet(request, member):
    config = payouts.get_settings()
    return _render(
        request,
        "wallet",
        "wallet",
        {
            "cash": cash.wallet_summary(member),
            "tokens": token_selectors.summary(member),
            "page_obj": _page(request, cash.statement(member), 15),
            "token_entries": token_selectors.statement(member)[:15],
            "bank_accounts": member.bank_accounts.exclude(status="removed"),
            "approved_accounts": member.bank_accounts.filter(status="approved"),
            "payout_settings": config,
            "problems": payouts.eligibility_problems(member, config),
            "request_key": uuid.uuid4().hex,
        },
    )


@member_page
@require_GET
def payout_history(request, member):
    queryset = (
        PayoutRequest.objects.filter(member=member).select_related("settlement").prefetch_related("events")
    )
    return _render(request, "payouts", "payouts", {"page_obj": _page(request, queryset)})


@member_page
@require_GET
def pairs(request, member):
    """Pair income: people counted on each side in every row, and what is paid and waiting."""
    return _render(request, "pairs", "pairs", {"member_record": member, **_income(member)})


@member_page
@require_GET
def profile(request, member):
    return _render(
        request,
        "profile",
        "account",
        {
            "member_record": member,
            "document_types": KycDocumentType.choices,
            "last_kyc": member.kyc_submissions.first(),
            "sponsor": member.sponsor_node.sponsor,
            "team": network.team_counts(member),
            "levels": referral_levels.build(member, 1, page_size=1)["tabs"],
            "income_status": commission_status(member),
            "transactions": cash.statement(member)[:8],
            **_income(member),
        },
    )


@member_page
@require_GET
def notifications(request, member):
    queryset = Notification.objects.filter(user=member.user)
    return _render(request, "notifications", "notifications", {"page_obj": _page(request, queryset)})


@login_required
@never_cache
@ensure_csrf_cookie
@require_GET
def support_list(request):
    return _render(
        request,
        "support",
        "support",
        {
            "page_obj": _page(request, SupportTicket.objects.filter(user=request.user)),
            "categories": TicketCategory.choices,
        },
    )


@login_required
@never_cache
@ensure_csrf_cookie
@require_GET
def ticket(request, ticket_id: int):
    item = get_object_or_404(SupportTicket, pk=ticket_id, user=request.user)
    return _render(request, "ticket", "support", {"ticket": item, "thread": item.messages.all()})


@never_cache
@ensure_csrf_cookie
@require_GET
def join(request):
    user = request.user if request.user.is_authenticated else None
    if user and Member.objects.filter(user=user).exists():
        return redirect("portal:home")
    code = request.GET.get("ref") or request.session.get(REFERRAL_SESSION_KEY, "")
    sponsor = members.find_by_code(code) if code else None
    return render(
        request,
        "portal/join.html",
        {
            "sponsor_code": sponsor.referral_code if sponsor else code,
            "sponsor_name": network.display_name(sponsor.full_name) if sponsor else "",
            "agreement_version": settings.MEMBER_AGREEMENT_VERSION,
        },
    )


@require_GET
def referral(request, code: str):
    """Remember who referred this visitor, then show the shop (or the joining form)."""
    sponsor = members.find_by_code(code)
    if sponsor is not None and sponsor.status == "active":
        request.session[REFERRAL_SESSION_KEY] = sponsor.referral_code
    if request.GET.get("join"):
        return redirect("portal:join")
    return redirect("cms:homepage")
