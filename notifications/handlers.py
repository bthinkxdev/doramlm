"""
Turn business events into in-app notices and emails.

Each runs after the business transaction committed. A failed email is retried by the outbox and
never undoes the transaction that caused it.
"""

from __future__ import annotations

from django.conf import settings
from django.urls import reverse

from core.branding import brand_name
from core.money import format_inr
from events.services import publish, subscribe
from members.models import Member
from members.services import email_verification_token
from notifications.services import create_notification, send_email


def _notify(user, title: str, body: str, *, key: str, email: bool = True) -> None:
    notification = create_notification(user=user, title=title, body=body)
    if email and user.email:
        publish("notification.email", {"notification_id": notification.pk}, dedupe_key=key)


@subscribe("notification.email")
def email_notification(payload: dict) -> None:
    from notifications.models import Notification

    item = Notification.objects.select_related("user").get(pk=payload["notification_id"])
    send_email(email=item.user.email, subject=f"{brand_name()}: {item.title}", message=item.body)


def send_verification_email(member: Member) -> None:
    link = settings.SITE_URL + reverse("accounts:verify-email", args=[email_verification_token(member)])
    send_email(
        email=member.email,
        subject=f"Verify your email for {brand_name()}",
        message=f"Hello {member.full_name},\n\nConfirm your email address:\n{link}\n\nThe link is valid for 48 hours.",
    )


@subscribe("member.registered")
def welcome_member(payload: dict) -> None:
    member = Member.objects.select_related("user").get(pk=payload["member_id"])
    _notify(
        member.user,
        "Welcome",
        f"Your membership {member.member_id} is ready.",
        key=f"welcome:{member.pk}",
        email=False,
    )


@subscribe("member.registered")
def verify_new_member(payload: dict) -> None:
    send_verification_email(Member.objects.get(pk=payload["member_id"]))


@subscribe("commission.credited")
def commission_notice(payload: dict) -> None:
    from compensation.models import Commission

    item = Commission.objects.select_related("beneficiary__user").get(pk=payload["commission_id"])
    _notify(
        item.beneficiary.user,
        f"{item.get_kind_display()} earning recorded",
        f"{format_inr(item.amount_paise)} is pending until {item.available_at:%d %b %Y}.",
        key=f"commission-email:{item.pk}",
    )


@subscribe("row.completed")
def row_notice(payload: dict) -> None:
    member = Member.objects.select_related("user").get(pk=payload["member_id"])
    _notify(
        member.user,
        f"Row {payload['row']} complete",
        f"All positions in row {payload['row']} of your team now qualify.",
        key=f"row-email:{member.pk}:{payload['row']}",
        email=False,
    )


@subscribe("payout.status_changed")
def payout_notice(payload: dict) -> None:
    from payouts.models import PayoutRequest, PayoutStatus

    item = PayoutRequest.objects.select_related("member__user").get(pk=payload["payout_id"])
    status = PayoutStatus(payload["status"]).label.lower()
    note = f" Note: {item.status_note}" if item.status_note and payload["status"] == item.status else ""
    _notify(
        item.member.user,
        f"Withdrawal {item.reference}: {status}",
        f"Your withdrawal of {format_inr(item.amount_paise)} is now {status}.{note}",
        key=f"payout-email:{item.pk}:{payload['status']}:{item.updated_at.timestamp()}",
    )


@subscribe("order.refunded")
def refund_notice(payload: dict) -> None:
    from payments.models import Refund

    refund = Refund.objects.select_related("order__customer_profile__user").get(pk=payload["refund_id"])
    order = refund.order
    body = f"{format_inr(refund.amount_paise)} has been refunded for order {order.order_number}."
    if order.customer_profile:
        _notify(order.customer_profile.user, "Refund completed", body, key=f"refund-email:{refund.pk}")
    elif (order.delivery_address_snapshot or {}).get("email"):
        send_email(email=order.delivery_address_snapshot["email"], subject=f"{brand_name()}: refund completed", message=body)


@subscribe("wallet.adjusted")
def adjustment_notice(payload: dict) -> None:
    from ledger.models import WalletAdjustment

    item = WalletAdjustment.objects.select_related("member__user").get(pk=payload["adjustment_id"])
    amount = format_inr(item.amount) if item.wallet == "cash" else f"{item.amount} tokens"
    _notify(item.member.user, "Wallet adjusted", f"{amount}: {item.reason}", key=f"adjust-email:{item.pk}")


@subscribe("support.replied")
def support_notice(payload: dict) -> None:
    from support.models import TicketMessage

    message = TicketMessage.objects.select_related("ticket__user").get(pk=payload["message_id"])
    _notify(
        message.ticket.user,
        f"Reply to {message.ticket.number}",
        "Our team replied to your support request.",
        key=f"support-email:{message.pk}",
    )


@subscribe("security.bank_account_added")
def bank_account_notice(payload: dict) -> None:
    member = Member.objects.select_related("user").get(pk=payload["member_id"])
    _notify(
        member.user,
        "Bank account added",
        "A bank account was added to your wallet. If this was not you, change your password and contact support.",
        key=f"bank-email:{member.pk}:{member.bank_accounts.count()}",
    )
