"""Build real records through the application services; nothing is faked in the database."""

from __future__ import annotations

import itertools
from decimal import Decimal

from django.contrib.auth import get_user_model

from cart.models import Cart, CartItem
from catalog.models import Category, Product
from checkout.services import create_checkout_session, place_order
from compensation.models import PlanStatus, ProductCompensation
from compensation.services import plans
from core.models import Currency
from events import services as events
from ledger import services as ledger
from ledger.models import AccountKind, EntryType
from members.models import Member
from members.services import Registration, activate, bootstrap_root, register_member
from payments.models import PaymentTransaction
from payments.services import confirm_payment_success

User = get_user_model()
PASSWORD = "Str0ng-Passphrase-77"
_counter = itertools.count(1)


def number() -> int:
    return next(_counter)


def currency() -> Currency:
    value, _ = Currency.objects.get_or_create(
        code="INR", defaults={"symbol": "₹", "exchange_rate_to_base": "1", "is_default": True}
    )
    if not value.is_default:
        value.is_default = True
        value.save(update_fields=["is_default"])
    return value


def superuser(username: str = ""):
    username = username or f"admin{number()}"
    return User.objects.create_superuser(username=username, email=f"{username}@corp.test", password=PASSWORD)


def root_member() -> Member:
    currency()
    return bootstrap_root(user=superuser(), full_name="Root Owner", mobile="9000000000")


def register(sponsor: Member, *, activated: bool = False, **overrides) -> Member:
    n = number()
    data = {
        "full_name": f"Member Number {n}",
        "email": f"member{n}@mail.test",
        "mobile": f"98{n:08d}",
        "username": f"member{n}",
        "password": PASSWORD,
        "sponsor_code": sponsor.referral_code,
        "accept_agreement": True,
        **overrides,
    }
    member = register_member(Registration(**data))
    if activated:
        activate(member, reason="test")
        member.refresh_from_db()
    return member


def chain(root: Member, length: int, *, activated: bool = True) -> list[Member]:
    """Each member sponsored by the previous one."""
    members, sponsor = [], root
    for _ in range(length):
        sponsor = register(sponsor, activated=activated, preference="left")
        members.append(sponsor)
    return members


def drain() -> None:
    """Process outbox events the way the worker would."""
    for _ in range(20):
        if not events.process_pending(limit=1000):
            return


def active_plan(actor, *, referral=None, rows=None, **settings):
    version = plans.create_plan(code=f"plan{number()}", name="Test plan", actor=actor)
    defaults = {"commission_holding_days": 0}
    if referral:
        defaults.update(referral_enabled=True, referral_max_total_bps=sum(referral))
    if rows:
        defaults.update(rows_enabled=True)
    plans.update_settings(version, {**defaults, **settings}, actor=actor)
    plans.replace_rules(
        version,
        referral=[{"level": level, "rate_bps": rate} for level, rate in enumerate(referral or [], 1)],
        rows=rows or [],
        actor=actor,
    )
    plans.transition(version, PlanStatus.PENDING_APPROVAL, actor=actor)
    plans.transition(version, PlanStatus.APPROVED, actor=actor)
    return plans.transition(version, PlanStatus.ACTIVE, actor=actor, legal_reference="LEGAL-TEST-1")


def product(price: str = "1000.00", stock: int = 1000, *, eligible: bool = True, bv: str = "", pv: int = 100, **comp) -> Product:
    n = number()
    category = Category.objects.create(name=f"Category {n}", slug=f"category-{n}")
    item = Product.objects.create(
        name=f"Product {n}",
        slug=f"product-{n}",
        sku=f"SKU-{n}",
        category=category,
        base_price=Decimal(price),
        mrp=Decimal(price),
        purchase_price=Decimal("1.00"),
        stock_quantity=stock,
    )
    if eligible:
        ProductCompensation.objects.create(
            product=item,
            referral_eligible=True,
            binary_eligible=True,
            bv_paise=int(Decimal(bv or price) * 100),
            pv=pv,
            **comp,
        )
    else:  # a product with no record at all earns referral commission, so "not eligible" is an explicit switch
        ProductCompensation.objects.create(product=item, referral_eligible=False)
    return item


def pending_order(buyer: Member | None, item: Product, *, quantity: int = 1, referral_code: str = "", token_units: int = 0):
    cur = currency()
    n = number()
    if buyer is not None:
        from accounts.services import ensure_customer_profile_for_user

        profile = ensure_customer_profile_for_user(user=buyer.user)
        cart = Cart.objects.create(customer_profile=profile, currency=cur)
    else:
        profile = None
        cart = Cart.objects.create(session_key=f"guest{n}", currency=cur)
    CartItem.objects.create(cart=cart, product=item, quantity=quantity, unit_price_at_add=item.base_price)
    session = create_checkout_session(cart=cart, customer_profile=profile)
    order = place_order(
        checkout_session_id=session.pk,
        idempotency_key=f"order-key-{n}",
        gateway_key="razorpay_upi",
        customer_profile=profile,
        buyer_user=buyer.user if buyer else None,
        is_guest_checkout=buyer is None,
        referral_code=referral_code,
        token_units=token_units,
        contact={"name": "Guest Buyer", "email": f"guest{n}@mail.test"},
    )
    tx = PaymentTransaction.objects.create(
        order=order,
        gateway_key="razorpay_upi",
        amount=order.total_amount,
        currency=cur,
        external_intent_id=f"order_test_{n}",
    )
    return order, tx


def paid_order(buyer: Member | None, item: Product, **kwargs):
    order, tx = pending_order(buyer, item, **kwargs)
    confirm_payment_success(payment_transaction=tx, external_transaction_id=f"pay_test_{tx.pk}")
    drain()
    order.refresh_from_db()
    return order


def set_activation_minimum(rupees) -> None:
    """The shop's minimum purchase that activates a member (0 = staff activate by hand)."""
    from core.services import get_site_settings

    settings = get_site_settings()
    settings.member_activation_min_amount = Decimal(rupees)
    settings.save(update_fields=["member_activation_min_amount"])


def give_cash(member: Member, paise: int) -> None:
    """Withdrawable money, booked through the ledger."""
    n = number()
    ledger.credit_pending(
        member, paise, entry_type=EntryType.REFERRAL_COMMISSION, expense_kind=AccountKind.COMMISSION_EXPENSE,
        key=f"seed:{n}", description="test earning",
    )
    ledger.release_pending(member, paise, key=f"seed-release:{n}", description="test release")
