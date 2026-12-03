"""
Platform figures computed from the authoritative records. Nothing here is estimated or cached.
Amounts are integer paise.
"""

from __future__ import annotations

from datetime import date, datetime, time

from django.db.models import Count, Q, Sum
from django.db.models.functions import Coalesce
from django.utils import timezone

from accounts.models import CustomerProfile
from compensation.models import BinaryVolumeEntry, Commission, VolumeType
from core.money import to_paise
from events.models import OutboxEvent
from ledger.models import EntryType, JournalEntry
from ledger.selectors import liabilities
from members.models import Member
from network.selectors import sponsor_team, team_counts
from orders.models import Order
from payments.models import PaymentStatus, PaymentTransaction, Refund, RefundStatus
from payouts.models import OPEN_STATUSES, PayoutRequest
from tokens.selectors import liability_units


def _range(start: date | None, end: date | None, field: str) -> Q:
    zone = timezone.get_current_timezone()
    query = Q()
    if start:
        query &= Q(**{f"{field}__gte": datetime.combine(start, time.min, zone)})
    if end:
        query &= Q(**{f"{field}__lte": datetime.combine(end, time.max, zone)})
    return query


def _sum(queryset, field: str) -> int:
    return queryset.aggregate(total=Coalesce(Sum(field), 0))["total"]


def platform_summary(start: date | None = None, end: date | None = None) -> dict:
    members = Member.objects.all()
    root = Member.objects.filter(is_root=True).first()
    teams = team_counts(root) if root else {"left": 0, "right": 0}
    paid = Order.objects.filter(_range(start, end, "paid_at"), paid_at__isnull=False)
    revenue = paid.aggregate(total=Sum("total_amount"))["total"]
    refunds = Refund.objects.filter(
        _range(start, end, "processed_at"), status=RefundStatus.PROCESSED
    )
    earned = Commission.objects.filter(_range(start, end, "created_at"))
    by_kind = {
        row["kind"]: row["total"] - row["reversed"]
        for row in earned.values("kind").annotate(total=Sum("amount_paise"), reversed=Sum("reversed_paise")).order_by()
    }
    wallet = liabilities()
    open_payouts = PayoutRequest.objects.filter(status__in=OPEN_STATUSES).aggregate(
        count=Count("id"), total=Coalesce(Sum("amount_paise"), 0)
    )
    paid_out = JournalEntry.objects.filter(
        _range(start, end, "created_at"), entry_type=EntryType.PAYOUT_SETTLEMENT
    )
    volume = BinaryVolumeEntry.objects.filter(_range(start, end, "created_at"))
    # Volume is booked once per ancestor, so count each order's sale once.
    sales_volume = (
        volume.filter(entry_type=VolumeType.CREDIT).values("order_id", "amount_paise").distinct()
    )
    return {
        "members_total": members.count(),
        "members_activated": members.filter(activated_at__isnull=False).count(),
        "members_pending": members.filter(activated_at__isnull=True, status="active").count(),
        "members_new": members.filter(_range(start, end, "created_at")).count(),
        "members_suspended": members.filter(status="suspended").count(),
        "retail_customers": CustomerProfile.objects.filter(
            user__member__isnull=True, user__is_staff=False, user__is_superuser=False
        ).count(),
        "root_direct_referrals": sponsor_team(root, level=1).count() if root else 0,
        "root_left_team": teams["left"],
        "root_right_team": teams["right"],
        "orders_paid": paid.count(),
        "sales_revenue_paise": to_paise(revenue) if revenue else 0,
        "refunds_count": refunds.count(),
        "refunds_paise": _sum(refunds, "amount_paise"),
        "eligible_volume_paise": sum(row["amount_paise"] for row in sales_volume),
        "referral_commissions_paise": by_kind.get("referral", 0),
        "binary_commissions_paise": by_kind.get("binary", 0),
        "row_rewards_paise": by_kind.get("row", 0),
        "joining_bonuses_paise": by_kind.get("joining", 0),
        "pair_income_paise": by_kind.get("pair", 0),
        "liability_pending_paise": wallet["member_pending"],
        "liability_available_paise": wallet["member_available"],
        "liability_reserved_paise": wallet["member_reserved"],
        "recoverable_paise": wallet["member_recoverable"],
        "token_liability_units": liability_units(),
        "withdrawals_open": open_payouts["count"],
        "withdrawals_open_paise": open_payouts["total"],
        "withdrawals_paid": paid_out.count(),
        "withdrawals_paid_paise": _sum(paid_out, "amount_paise"),
        "payment_failures": PaymentTransaction.objects.filter(
            _range(start, end, "created_at"), status=PaymentStatus.FAILED
        ).count(),
        "payments_needing_refund": PaymentTransaction.objects.filter(
            status=PaymentStatus.SUCCESS, metadata__has_key="needs_refund"
        ).count(),
        "events_dead": OutboxEvent.objects.filter(status="dead").count(),
        "events_waiting": OutboxEvent.objects.filter(status__in=["pending", "failed"]).count(),
    }
