"""Outbox subscribers for the compensation engine."""

from compensation.services import orders, rows
from events.services import subscribe
from members.models import Member


@subscribe("order.paid")
def on_order_paid(payload: dict) -> None:
    orders.process_paid_order(payload["order_id"])


@subscribe("order.refunded")
def on_order_refunded(payload: dict) -> None:
    orders.process_reversal(payload["order_id"], f"refund:{payload['refund_id']}")


@subscribe("order.cancelled")
def on_order_cancelled(payload: dict) -> None:
    orders.process_reversal(payload["order_id"], f"cancel:{payload['order_id']}")


@subscribe("member.placed")
def on_member_placed(payload: dict) -> None:
    rows.evaluate_after_change(payload["member_id"])


@subscribe("member.moved")
def on_member_moved(payload: dict) -> None:
    for member in Member.objects.filter(pk__in=payload["member_ids"]).order_by("pk"):
        rows.evaluate_member(member)


@subscribe("member.eligibility_changed")
def on_eligibility_changed(payload: dict) -> None:
    rows.evaluate_after_change(payload["member_id"])
