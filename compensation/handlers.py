"""Outbox subscribers for the compensation engine."""

from compensation.services import orders, pairs, rows
from events.services import subscribe
from members.models import Member


@subscribe("order.paid")
def on_order_paid(payload: dict) -> None:
    orders.process_paid_order(payload["order_id"])


@subscribe("member.placed")
def on_member_placed(payload: dict) -> None:
    member = Member.objects.filter(pk=payload["member_id"], activated_at__isnull=False).first()
    if member is not None:
        pairs.record_activation(member)  # activated by a purchase before they had a place in the tree
    rows.evaluate_after_change(payload["member_id"])


@subscribe("member.moved")
def on_member_moved(payload: dict) -> None:
    pairs.recount(payload["member_ids"])
    for member in Member.objects.filter(pk__in=payload["member_ids"]).order_by("pk"):
        rows.evaluate_member(member)


@subscribe("member.eligibility_changed")
def on_eligibility_changed(payload: dict) -> None:
    rows.evaluate_after_change(payload["member_id"])
