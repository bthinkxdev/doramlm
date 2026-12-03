"""
Explicit output and input shapes. Models are never serialised wholesale, so adding a column
can never leak it.
"""

from __future__ import annotations

from decimal import Decimal

from rest_framework import serializers

from core.money import format_inr, to_paise
from members.photos import photo_url


def money(paise: int) -> dict:
    return {"paise": paise, "display": format_inr(paise)}


class RupeeField(serializers.DecimalField):
    """A rupee amount from the client, converted exactly to paise."""

    def __init__(self, **kwargs):
        super().__init__(max_digits=14, decimal_places=2, min_value=Decimal("0.01"), **kwargs)

    def to_internal_value(self, data):
        return to_paise(super().to_internal_value(data))


class LoginInput(serializers.Serializer):
    identifier = serializers.CharField(max_length=254)
    password = serializers.CharField(max_length=128, trim_whitespace=False)


class RegistrationInput(serializers.Serializer):
    sponsor_code = serializers.CharField(max_length=16)
    full_name = serializers.CharField(max_length=150)
    mobile = serializers.CharField(max_length=15)
    accept_agreement = serializers.BooleanField()
    preference = serializers.ChoiceField(choices=["auto", "left", "right"], default="auto")
    email = serializers.EmailField(required=False, default="")
    username = serializers.CharField(max_length=150, required=False, default="")
    password = serializers.CharField(max_length=128, required=False, default="", trim_whitespace=False)


class AddMemberInput(serializers.Serializer):
    """A member adding someone to their team. The server, not this form, decides where they may go."""

    sponsor_code = serializers.CharField(max_length=16, required=False, default="", allow_blank=True)
    full_name = serializers.CharField(max_length=150)
    mobile = serializers.CharField(max_length=15)
    email = serializers.EmailField()
    username = serializers.CharField(max_length=150)
    password = serializers.CharField(max_length=128, trim_whitespace=False)
    accept_agreement = serializers.BooleanField()
    parent_code = serializers.CharField(max_length=16, required=False, default="", allow_blank=True)
    side = serializers.ChoiceField(choices=["L", "R"], required=False, default="", allow_blank=True)


class KycInput(serializers.Serializer):
    document_type = serializers.ChoiceField(choices=["pan", "aadhaar", "passport", "voter_id", "driving_licence"])
    number = serializers.CharField(max_length=24)
    document = serializers.FileField()


class PhotoInput(serializers.Serializer):
    photo = serializers.FileField()


class BankAccountInput(serializers.Serializer):
    holder_name = serializers.CharField(max_length=150)
    bank_name = serializers.CharField(max_length=120)
    account_number = serializers.CharField(max_length=24)
    ifsc = serializers.CharField(max_length=11)


class PayoutInput(serializers.Serializer):
    amount = RupeeField()
    bank_account = serializers.IntegerField(min_value=1, max_value=2**62)
    idempotency_key = serializers.CharField(max_length=64)


class TicketInput(serializers.Serializer):
    subject = serializers.CharField(max_length=150)
    category = serializers.ChoiceField(choices=["order", "payment", "wallet", "network", "grievance", "other"])
    body = serializers.CharField(max_length=4000)


class ReplyInput(serializers.Serializer):
    body = serializers.CharField(max_length=4000)


def member_profile(member) -> dict:
    return {
        "member_id": member.member_id,
        "full_name": member.full_name,
        "email": member.email,
        "mobile": member.mobile,
        "referral_code": member.referral_code,
        "photo": photo_url(member),
        "status": member.status,
        "activated": member.is_activated,
        "email_verified": member.email_verified_at is not None,
        "kyc_status": member.kyc_status,
        "registered_on": member.created_at.date().isoformat(),
    }


def team_row(node) -> dict:
    """A sponsor-tree descendant: no contact, address or financial data."""
    from network.selectors import display_name

    return {
        "member_id": node.member.member_id,
        "name": display_name(node.member.full_name),
        "status": node.member.status,
        "activated": node.member.activated_at is not None,
        "registered_on": node.created_at.date().isoformat(),
    }


def placement_row(position, base_depth: int) -> dict:
    from network.selectors import public_node

    data = public_node(position)
    data["row"] = position.depth - base_depth
    data["parent_id"] = position.parent.member_id if position.parent else None
    return data


def commission(item) -> dict:
    return {
        "id": item.pk,
        "kind": item.kind,
        "level": item.level,
        "pairs": item.pair_settlement.pairs if item.pair_settlement_id else None,
        "order_number": item.order.order_number if item.order else None,
        "base": money(item.base_paise),
        "rate_percent": item.rate_bps / 100,
        "amount": money(item.amount_paise),
        "reversed": money(item.reversed_paise),
        "status": item.status,
        "available_on": item.available_at.date().isoformat(),
        "plan_version": str(item.version),
        "created_at": item.created_at.isoformat(),
    }


def statement_line(line) -> dict:
    from ledger.models import CREDIT_NORMAL_KINDS

    sign = 1 if (line.direction == "C") == (line.account.kind in CREDIT_NORMAL_KINDS) else -1
    return {
        "id": line.pk,
        "reference": str(line.entry.uid),
        "type": line.entry.entry_type,
        "description": line.entry.description,
        "bucket": line.account.kind.replace("member_", ""),
        "change": money(sign * line.amount_paise),
        "balance_after": money(line.balance_after_paise),
        "at": line.entry.created_at.isoformat(),
    }


def token_line(entry) -> dict:
    return {
        "id": entry.pk,
        "type": entry.entry_type,
        "description": entry.description,
        "available_change": entry.available_delta,
        "reserved_change": entry.reserved_delta,
        "expires_at": entry.expires_at.isoformat() if entry.expires_at else None,
        "at": entry.created_at.isoformat(),
    }


def bank_account(account) -> dict:
    return {
        "id": account.pk,
        "holder_name": account.holder_name,
        "bank_name": account.bank_name,
        "ifsc": account.ifsc,
        "account_masked": f"XXXX{account.account_last4}",
        "status": account.status,
        "rejection_reason": account.rejection_reason,
    }


def payout(item) -> dict:
    settlement = getattr(item, "settlement", None)
    return {
        "id": item.pk,
        "reference": item.reference,
        "amount": money(item.amount_paise),
        "fee": money(item.fee_paise),
        "tax": money(item.tax_paise),
        "net": money(item.net_paise),
        "status": item.status,
        "note": item.status_note,
        "account_masked": f"{item.bank_name} XXXX{item.account_last4}",
        "utr": settlement.utr if settlement else None,
        "settled_on": settlement.settled_on.isoformat() if settlement else None,
        "requested_at": item.created_at.isoformat(),
        "can_cancel": item.status == "requested",
    }


def product(item) -> dict:
    """Public catalogue data only: never the purchase price."""
    image = next((i for i in item.images.all() if i.is_primary), None) or next(iter(item.images.all()), None)
    return {
        "id": item.pk,
        "name": item.name,
        "slug": item.slug,
        "category": item.category.name,
        "price": str(item.effective_base_price),
        "mrp": str(item.effective_mrp),
        "in_stock": item.is_in_stock,
        "image": image.image.url if image and image.image else None,
        "url": item.get_absolute_url(),
    }


def order(item, *, detail: bool = False) -> dict:
    data = {
        "id": item.pk,
        "order_number": item.order_number,
        "status": item.order_status,
        "payment_state": item.payment_state,
        "total": str(item.total_amount),
        "placed_at": item.created_at.isoformat(),
    }
    if detail:
        data["items"] = [
            {
                "name": line.product.name,
                "variant": line.variant_name,
                "quantity": line.quantity,
                "unit_price": str(line.unit_price),
            }
            for line in item.items.all()
        ]
    return data
