"""
Replay about two months of network activity through the real services.

Sign-ups, sponsorship and placement, orders and payments, joining bonuses, pair income, repurchase level income,
identity checks, bank accounts and withdrawals are all produced by the same code that runs in
production, with the clock moved back so each thing happens on its own day. Every figure shown
afterwards, from a member's wallet to the company liabilities, is therefore calculated, not typed in.

Only the people, pictures, payments and bank references are invented. Run it on a database that
holds nothing else (``config.settings.demo``); ``seed_demo`` enforces that.
"""

from __future__ import annotations

import io
import logging
import random
import secrets
import uuid
from collections import Counter, defaultdict
from contextlib import ExitStack
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone as dt_timezone
from typing import Callable
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.test.utils import override_settings
from django.utils import timezone
from PIL import Image, ImageDraw

from accounts.models import Address
from accounts.services import ensure_customer_profile_for_user
from cart.models import Cart, CartItem
from checkout.services import create_checkout_session, place_order, update_checkout_session
from compensation.models import Commission, PlanStatus
from compensation.selectors import active_version
from compensation.services import pairs, plans
from compensation.services.earnings import release_due
from core.exceptions import BusinessError
from core.models import Currency
from events import services as events
from events.models import OutboxEvent, OutboxStatus
from ledger import selectors as ledger_selectors
from members import photos
from members import services as members_services
from members.models import KycStatus, Member
from members.services import Registration
from network import services as network
from orders.models import Order, OrderStatus
from orders.plugins import order_confirmed_registry
from orders.services import transition_order_status
from payments.models import PaymentTransaction
from payments.services import confirm_payment_success
from payouts import services as payouts
from payouts.models import OPEN_STATUSES, PayoutRequest, PayoutStatus, SettlementMethod
from support import services as support
from support.models import TicketCategory

from . import avatars, people as people_data, products as product_data

User = get_user_model()

JOIN_BUY_RATE = 0.88  # share of new members who buy within days of joining; the rest stay inactive
REVIEW_REJECTION = "The document photo is not clear enough. Please upload a sharper copy."
DEMO_LEGAL_REFERENCE = "DEMO-ONLY: invented plan used for demonstration, not legal approval"
SHIP_STAGES = [
    (1, OrderStatus.READY_TO_SHIP),
    (2, OrderStatus.PICKED_UP),
    (3, OrderStatus.IN_TRANSIT),
    (4, OrderStatus.OUT_FOR_DELIVERY),
    (5, OrderStatus.DELIVERED),
]
# What happens to successive withdrawals, so the queue always shows every stage once enough exist.
WITHDRAWAL_GOALS = ["settled", "settled", "settled", "rejected", "settled", "processing", "approved", "under_review", "hold", "requested"]
TICKETS = [
    (TicketCategory.ORDER, "My order has not arrived yet", "It has been a few days since the order was confirmed. Could you check where it is?"),
    (TicketCategory.NETWORK, "Where can I see my left and right team?", "I joined last week and want to see who is placed under me on each side."),
    (TicketCategory.WALLET, "Withdrawal still under review", "I requested a withdrawal earlier this week and it still shows as under review."),
    (TicketCategory.PAYMENT, "Need a copy of my invoice", "Please share the tax invoice for my last order for my records."),
    (TicketCategory.NETWORK, "How is my pair income calculated?", "I would like to understand how many pairs I have formed and when they are paid."),
    (TicketCategory.OTHER, "Change my delivery address", "I am moving and would like deliveries to go to a new address."),
]
STAFF_REPLIES = [
    "Thank you for writing in. We have looked into this and it is being handled. You will see the update in your account shortly.",
    "Hello, we have checked your account and everything is in order. Please let us know if anything still looks wrong.",
    "Thanks for your patience. This is now sorted; the details are visible in your account.",
]


class Clock:
    """A settable stand-in for ``timezone.now``."""

    def __init__(self, start: datetime):
        self.value = start

    def now(self) -> datetime:
        return self.value

    def at(self, day: date, hour: int, minute: int = 0) -> None:
        local = datetime.combine(day, time(hour, minute), tzinfo=timezone.get_current_timezone())
        self.value = local.astimezone(dt_timezone.utc)

    def tick(self, rng: random.Random, low: int = 2, high: int = 20) -> None:
        self.value += timedelta(minutes=rng.randint(low, high), seconds=rng.randint(0, 59))


@dataclass
class Participant:
    person: people_data.Person
    member: Member | None = None
    joined_on: int = 0
    address: Address | None = None
    directs: int = 0
    orders: int = 0
    bank_id: int | None = None
    last_payout_day: int = -99
    kyc_resubmitted: bool = False


@dataclass
class Tracked:
    payout_id: int
    goal: str
    last_step_day: int
    gap: int = 0


@dataclass
class Report:
    members: int = 0
    orders: int = 0
    sales_paise: int = 0
    earnings: dict = field(default_factory=dict)
    payouts: dict = field(default_factory=dict)
    problems: list = field(default_factory=list)
    skipped: Counter = field(default_factory=Counter)
    failed_events: int = 0
    admin_username: str = ""
    ops_username: str = ""
    logins: list = field(default_factory=list)


def _document_image(title: str, lines: list[str]) -> bytes:
    """A plainly labelled sample card, used where a real document or receipt would be."""
    image = Image.new("RGB", (900, 560), "#f4f1e8")
    draw = ImageDraw.Draw(image)
    draw.rectangle((20, 20, 880, 540), outline="#9a8f6f", width=4)
    draw.rectangle((20, 20, 880, 110), fill="#2f5d50")
    draw.text((50, 50), title, fill="#ffffff", font=product_data._font(36))
    y = 160
    for line in lines:
        draw.text((50, y), line, fill="#1c2321", font=product_data._font(30))
        y += 60
    draw.text((50, 480), "SAMPLE - INVENTED FOR DEMONSTRATION", fill="#a12a3c", font=product_data._font(26))
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", quality=85)
    return buffer.getvalue()


def _upload(name: str, data: bytes) -> SimpleUploadedFile:
    return SimpleUploadedFile(name, data, content_type="image/jpeg")


class Simulation:
    def __init__(
        self, *, member_count: int, days: int, seed: int, password: str, log: Callable[[str], None], existing: bool = False,
        presentation: bool = False,
    ):
        self.count = max(member_count, 8)
        self.days = max(days, 14)
        self.rng = random.Random(seed)
        self.seed = seed
        self.password = password
        self.log = log
        self.existing = existing  # add to a database that already holds real records
        # A tidy network for showing the system: numbered members in a full binary tree, each referred by the
        # member above them, everyone activated by a purchase, and no identity checks, banks or withdrawals.
        self.presentation = presentation
        self.outbox_floor = 0
        self.report = Report()
        self.people = (people_data.numbered_people if presentation else people_data.make_people)(self.count, seed)
        self.participants: dict[int, Participant] = {}
        self.ordered: list[Participant] = []  # joined members, in order
        self.scheduled: dict[int, list[Callable[[], None]]] = defaultdict(list)
        self.shipments: list[list] = []  # [order_id, placed_day, stages_done]
        self.tracked: list[Tracked] = []
        self.payouts_made = 0
        self.pending_review: list[tuple[int, Participant, int]] = []
        self.currency = None
        self.catalogue = []
        self.kit = None
        self.admin = None
        self.ops = None
        self.clock: Clock | None = None
        self.day_index = 0
        self.today: date | None = None

    # ------------------------------------------------------------------ helpers
    def attempt(self, label: str, action: Callable[[], object]):
        """Run an optional step; a business rule saying no is counted, anything else is a real bug."""
        try:
            with transaction.atomic():
                return action()
        except BusinessError as exc:
            self.report.skipped[f"{label}: {exc.code if hasattr(exc, 'code') else 'refused'}"] += 1
            return None

    def later(self, days_ahead: int, action: Callable[[], None]) -> None:
        target = self.day_index + max(days_ahead, 0)
        if target < self.days:
            self.scheduled[target].append(action)

    def drain(self) -> None:
        """Process the outbox as the worker would, treating events as due on the simulated day."""
        for _ in range(30):
            ids = list(
                OutboxEvent.objects.filter(
                    pk__gt=self.outbox_floor, status__in=[OutboxStatus.PENDING, OutboxStatus.FAILED]
                ).values_list("pk", flat=True)
            )
            if not ids:
                return
            OutboxEvent.objects.filter(pk__in=ids).update(next_attempt_at=self.clock.now())
            if not sum(1 for pk in ids if events.process_event(pk)):
                return

    def stamp_user(self, user) -> None:
        User.objects.filter(pk=user.pk).update(date_joined=self.clock.now())

    # ------------------------------------------------------------------ set-up
    def setup(self) -> None:
        self.currency, _ = Currency.objects.get_or_create(
            code="INR", defaults={"symbol": "₹", "exchange_rate_to_base": "1", "is_default": True}
        )
        if not self.currency.is_default:
            self.currency.is_default = True
            self.currency.save(update_fields=["is_default"])
        if self.existing:
            self.admin = User.objects.filter(is_superuser=True, is_active=True).order_by("pk").first()
            if self.admin is None:
                raise BusinessError("There is no administrator account to make the root member.")
            # The reviewer exists only to act on checks and withdrawals; nobody can sign in as it.
            self.ops, created = User.objects.get_or_create(
                username="demo.operations", defaults={"email": "operations@example.com", "first_name": "Operations", "last_name": "Team"}
            )
            if created:
                self.ops.set_unusable_password()
                self.ops.save(update_fields=["password"])
        else:
            self.admin = User.objects.create_superuser(
                username="admin", email="admin@example.com", password=self.password, first_name="Dora", last_name="Admin"
            )
            self.ops = User.objects.create_superuser(
                username="operations", email="operations@example.com", password=self.password,
                first_name="Operations", last_name="Team",
            )
            self.stamp_user(self.admin)
            self.stamp_user(self.ops)
        self.catalogue = product_data.build_catalogue()
        self.kit = next(p for p in self.catalogue if p.name == product_data.STARTER_KIT)
        self.build_plan()
        config = payouts.get_settings()
        if config.enabled:
            return
        config.enabled = True
        config.min_paise = 30_000
        config.max_paise = 5_000_000
        config.max_open_requests = 1
        config.fee_flat_paise = 1_000
        config.tax_bps = 200  # invented demonstration rate
        config.save()

    def build_plan(self) -> None:
        version = plans.create_plan(code="dora-demo", name="Dora Demo Plan", description="Invented plan for demonstration.", actor=self.admin)
        plans.update_settings(
            version,
            {
                "commission_holding_days": 0,
                "referral_enabled": True,
                "referral_max_total_bps": 1500,
                "referral_repurchase_only": True,
                "referral_settlement": "monthly",
                "joining_enabled": True,
                "joining_bonus_paise": 10_000,
                "pair_enabled": True,
                "pair_rate_paise": 10_000,
                "pair_weekly_cap": 50,
            },
            actor=self.admin,
        )
        plans.replace_rules(
            version,
            referral=[{"level": level, "rate_bps": rate} for level, rate in enumerate((500, 400, 300, 200, 100), 1)],
            rows=[],
            actor=self.admin,
        )
        plans.transition(version, PlanStatus.PENDING_APPROVAL, actor=self.admin)
        plans.transition(version, PlanStatus.APPROVED, actor=self.ops)
        plans.transition(version, PlanStatus.ACTIVE, actor=self.ops, legal_reference=DEMO_LEGAL_REFERENCE)

    # ------------------------------------------------------------------ members
    def give_photo(self, participant: Participant) -> None:
        person = participant.person
        data = avatars.draw_avatar(person.seed, female=person.female, mature=person.mature)
        photos.set_photo(participant.member, _upload(f"{participant.member.member_id}.jpg", data))

    def create_root(self) -> None:
        participant = Participant(self.people[0])
        person = participant.person
        name = (self.admin.get_full_name() if self.existing else "") or person.full_name
        member = members_services.bootstrap_root(user=self.admin, full_name=name, mobile=person.mobile)
        participant.member = member
        if not self.existing:
            self.admin.first_name, _, self.admin.last_name = person.full_name.partition(" ")
            self.admin.save(update_fields=["first_name", "last_name"])
        self.give_photo(participant)
        self.participants[member.pk] = participant
        self.ordered.append(participant)
        self.drain()

    def pick_sponsor(self) -> Participant:
        activated = set(Member.objects.filter(activated_at__isnull=False).values_list("pk", flat=True))
        weights = []
        for candidate in self.ordered:
            weight = 1 + 2 * min(candidate.directs, 3)
            weights.append(weight * (3 if candidate.member.pk in activated else 0.4))
        return self.rng.choices(self.ordered, weights)[0]

    def join(self, person: people_data.Person) -> None:
        if self.presentation:
            slot = len(self.ordered)  # the n-th joiner goes under joiner (n-1)//2, left first: levels fill in order
            sponsor = self.ordered[(slot - 1) // 2]
            placement = {"parent_code": sponsor.member.member_id, "side": "L" if slot % 2 else "R"}
        else:
            sponsor = self.pick_sponsor()
            preference = self.rng.choices(
                [network.Preference.AUTO, network.Preference.LEFT, network.Preference.RIGHT], [5, 3, 3]
            )[0]
            placement = {"preference": preference}
        member = members_services.register_member(
            Registration(
                full_name=person.full_name,
                email=person.email,
                mobile=person.mobile,
                sponsor_code=sponsor.member.referral_code,
                accept_agreement=True,
                username=person.username,
                password=self.password,
                **placement,
            )
        )
        self.stamp_user(member.user)
        participant = Participant(person, member, joined_on=self.day_index)
        self.participants[member.pk] = participant
        self.ordered.append(participant)
        sponsor.directs += 1
        self.give_photo(participant)
        self.drain()
        self.plan_life(participant)

    def plan_life(self, participant: Participant) -> None:
        """Decide, once, what this member does over the following weeks."""
        rng = self.rng
        if self.presentation:
            self.later(0, lambda p=participant: self.verify_email(p))
            self.later(0, lambda p=participant: self.buy_kit(p))
            return
        if rng.random() < 0.9:
            self.later(rng.randint(0, 2), lambda p=participant: self.verify_email(p))
        if rng.random() < JOIN_BUY_RATE:
            self.later(rng.randint(0, 2), lambda p=participant: self.buy_kit(p))
            if rng.random() < 0.85:
                self.later(rng.randint(2, 12), lambda p=participant: self.submit_kyc(p))
            if rng.random() < 0.18:
                self.later(rng.randint(3, 25), lambda p=participant: self.open_ticket(p))

    def verify_email(self, participant: Participant) -> None:
        member = participant.member
        members_services.verify_email(members_services.email_verification_token(member))

    # ------------------------------------------------------------------ orders
    def address_for(self, participant: Participant) -> Address:
        if participant.address is None:
            person = participant.person
            profile = ensure_customer_profile_for_user(user=participant.member.user)
            profile.phone = participant.member.mobile
            profile.save(update_fields=["phone"])
            participant.address = Address.objects.create(
                customer_profile=profile, label="Home", line1=person.line1, line2=person.post_office,
                city=person.city, state="Kerala", pincode=person.pincode, is_default=True,
            )
        return participant.address

    def place_paid_order(self, participant: Participant, lines: list[tuple[object, int]]) -> Order:
        member = participant.member
        address = self.address_for(participant)
        profile = address.customer_profile
        cart = Cart.objects.create(customer_profile=profile, currency=self.currency)
        for product, quantity in lines:
            CartItem.objects.create(cart=cart, product=product, quantity=quantity, unit_price_at_add=product.base_price)
        session = create_checkout_session(cart=cart, customer_profile=profile)
        update_checkout_session(checkout_session=session, address=address)
        order = place_order(
            checkout_session_id=session.pk,
            idempotency_key=f"demo-{uuid.uuid4().hex}",
            gateway_key="razorpay_upi",
            customer_profile=profile,
            buyer_user=member.user,
        )
        payment = PaymentTransaction.objects.create(
            order=order, gateway_key="razorpay_upi", amount=order.total_amount, currency=self.currency,
            external_intent_id=f"demo_order_{order.pk}",
        )
        confirm_payment_success(payment_transaction=payment, external_transaction_id=f"demo_pay_{payment.pk}")
        self.drain()
        order.refresh_from_db()
        self.shipments.append([order.pk, self.day_index, 0])
        participant.orders += 1
        self.report.orders += 1
        self.report.sales_paise += int(order.total_amount * 100)
        return order

    def buy_kit(self, participant: Participant) -> None:
        self.place_paid_order(participant, [(self.kit, 1)])
        self.later(self.rng.randint(3, 9), lambda p=participant: self.reorder(p))

    def reorder(self, participant: Participant) -> None:
        pool = [p for p in self.catalogue if p.pk != self.kit.pk or self.rng.random() < 0.2]
        picks = self.rng.sample(pool, k=self.rng.randint(1, 4))
        lines = [(product, self.rng.randint(1, 3)) for product in picks]
        self.place_paid_order(participant, lines)
        self.later(self.rng.randint(4, 12), lambda p=participant: self.reorder(p))

    def progress_shipments(self) -> None:
        for entry in self.shipments:
            order_id, placed, done = entry
            age = self.day_index - placed
            while done < len(SHIP_STAGES) and age >= SHIP_STAGES[done][0]:
                order = Order.objects.get(pk=order_id)
                with transaction.atomic():
                    transition_order_status(
                        order=order, new_status=SHIP_STAGES[done][1], actor=self.ops, send_notifications=False, force=True
                    )
                done += 1
                entry[2] = done
        self.shipments = [entry for entry in self.shipments if entry[2] < len(SHIP_STAGES)]

    # ------------------------------------------------------------------ identity and bank
    def submit_kyc(self, participant: Participant) -> None:
        member = Member.objects.get(pk=participant.member.pk)
        if member.kyc_status in (KycStatus.PENDING, KycStatus.VERIFIED):
            return
        last4 = f"{self.rng.randrange(10_000):04d}"
        document = _upload(
            "document.jpg",
            _document_image("IDENTITY DOCUMENT", [member.full_name, f"Number ending {last4}", member.mobile]),
        )
        submission = members_services.submit_kyc(
            member, document_type="aadhaar", number=f"XXXXXXXX{last4}", document=document
        )
        reject = not participant.kyc_resubmitted and self.rng.random() < 0.1
        wait = self.rng.randint(1, 3)
        self.later(wait, lambda s=submission, p=participant, r=reject: self.review_kyc(s, p, r))

    def review_kyc(self, submission, participant: Participant, reject: bool) -> None:
        if self.rng.random() < 0.06 and not reject:
            return  # left waiting, so the review queue is not empty
        members_services.review_kyc(
            submission, approve=not reject, actor=self.ops, reason=REVIEW_REJECTION if reject else ""
        )
        if reject:
            participant.kyc_resubmitted = True
            self.later(self.rng.randint(1, 3), lambda p=participant: self.submit_kyc(p))
        elif self.rng.random() < 0.95:
            self.later(self.rng.randint(0, 2), lambda p=participant: self.add_bank(p))

    def add_bank(self, participant: Participant) -> None:
        member = participant.member
        bank_name, code = self.rng.choice(people_data.BANKS)
        account = payouts.add_bank_account(
            member,
            holder_name=member.full_name,
            bank_name=bank_name,
            account_number=f"{self.rng.randrange(10**11, 10**12)}",
            ifsc=f"{code[:4]}0{self.rng.randrange(10**5, 10**6)}",
        )
        participant.bank_id = account.pk
        self.later(1, lambda a=account: payouts.review_bank_account(a, approve=True, actor=self.ops))

    # ------------------------------------------------------------------ withdrawals
    def request_withdrawals(self) -> None:
        for participant in self.ordered:
            if participant.bank_id is None or self.day_index - participant.last_payout_day < 8:
                continue
            if participant.member.payouts.filter(status__in=OPEN_STATUSES).exists():
                continue
            if self.rng.random() > 0.45:
                continue
            member = participant.member
            available = ledger_selectors.wallet_summary(member)["available"]
            if available < 40_000:
                continue
            amount = int(available * self.rng.uniform(0.55, 1.0)) // 10_000 * 10_000
            if amount < payouts.get_settings().min_paise:
                continue
            payout = self.attempt(
                "withdrawal",
                lambda m=member, a=amount, b=participant.bank_id: payouts.request_payout(
                    m, amount_paise=a, bank_account_id=b, idempotency_key=uuid.uuid4().hex
                ),
            )
            if payout is None:
                continue
            participant.last_payout_day = self.day_index
            goal = WITHDRAWAL_GOALS[self.payouts_made % len(WITHDRAWAL_GOALS)]
            self.payouts_made += 1
            self.tracked.append(Tracked(payout.pk, goal, self.day_index, self.rng.randint(0, 1)))

    def progress_withdrawals(self) -> None:
        sequence = ["review", "approve", "process", "settle"]
        for item in list(self.tracked):
            if self.day_index - item.last_step_day < item.gap:
                continue
            payout = PayoutRequest.objects.get(pk=item.payout_id)
            status = payout.status
            if item.goal == "requested" and status == PayoutStatus.REQUESTED:
                self.tracked.remove(item)
                continue
            if item.goal == "rejected" and status == PayoutStatus.UNDER_REVIEW:
                self.attempt("reject", lambda: payouts.act(payout.pk, "reject", actor=self.ops, note="Bank details could not be matched to the verified identity."))
                self.tracked.remove(item)
                continue
            if item.goal == "hold" and status == PayoutStatus.UNDER_REVIEW:
                self.attempt("hold", lambda: payouts.act(payout.pk, "hold", actor=self.ops, note="Waiting for the member to confirm the account holder name."))
                self.tracked.remove(item)
                continue
            reached = {
                "under_review": PayoutStatus.UNDER_REVIEW,
                "approved": PayoutStatus.APPROVED,
                "processing": PayoutStatus.PROCESSING,
            }.get(item.goal)
            if reached == status:
                self.tracked.remove(item)
                continue
            step = {
                PayoutStatus.REQUESTED: sequence[0],
                PayoutStatus.UNDER_REVIEW: sequence[1],
                PayoutStatus.APPROVED: sequence[2],
                PayoutStatus.PROCESSING: sequence[3],
            }.get(status)
            if step is None:
                self.tracked.remove(item)
                continue
            if step == "settle":
                self.settle(payout)
                self.tracked.remove(item)
                continue
            self.attempt(step, lambda: payouts.act(payout.pk, step, actor=self.ops))
            item.last_step_day = self.day_index
            item.gap = self.rng.randint(0, 2)

    def settle(self, payout: PayoutRequest) -> None:
        reference = f"DEMO{self.rng.randrange(10**11, 10**12)}"
        proof = _upload(
            "receipt.jpg",
            _document_image("BANK TRANSFER", [payout.holder_name, f"Reference {reference}", f"Net {payout.net_paise / 100:,.2f} INR"]),
        )
        self.attempt(
            "settle",
            lambda: payouts.settle(
                payout.pk,
                method=self.rng.choice([SettlementMethod.NEFT, SettlementMethod.IMPS, SettlementMethod.UPI]),
                utr=reference,
                settled_on=timezone.localdate(),
                proof=proof,
                actor=self.ops,
            ),
        )

    # ------------------------------------------------------------------ support
    def open_ticket(self, participant: Participant) -> None:
        category, subject, body = self.rng.choice(TICKETS)
        user = participant.member.user
        ticket = support.open_ticket(user, subject=subject, category=category, body=body)
        if self.rng.random() < 0.75:
            resolved = self.rng.random() < 0.6
            self.later(
                self.rng.randint(0, 2),
                lambda t=ticket, r=resolved: support.reply(
                    t, author=self.ops, body=self.rng.choice(STAFF_REPLIES), from_staff=True, resolve=r
                ),
            )

    # ------------------------------------------------------------------ the days
    def end_of_day(self) -> None:
        self.clock.at(self.today, 23, 40)
        pairs.run_settlement(self.today)
        release_due(now=self.clock.now())
        self.drain()

    def run_day(self, joins: list[people_data.Person]) -> None:
        self.clock.at(self.today, 9, 0)
        for person in joins:
            self.clock.tick(self.rng)
            self.join(person)
        for action in list(self.scheduled.pop(self.day_index, [])):
            self.clock.tick(self.rng)
            self.attempt("scheduled step", action)
        self.clock.at(self.today, 14, 0)
        self.request_withdrawals()
        self.clock.at(self.today, 16, 0)
        self.progress_withdrawals()
        self.clock.at(self.today, 18, 0)
        self.progress_shipments()
        self.end_of_day()

    def join_schedule(self) -> dict[int, list[people_data.Person]]:
        """Growth that starts slowly and speeds up, like a real launch."""
        rest = self.people[1:]
        schedule: dict[int, list[people_data.Person]] = defaultdict(list)
        total = len(rest)
        for index, person in enumerate(rest, start=1):
            day = 1 + int(((index / total) ** 1.3) * (self.days - 3))
            schedule[min(day, self.days - 1)].append(person)
        return schedule

    def run(self) -> Report:
        real_now = timezone.now()
        if self.existing and active_version() is not None:
            raise BusinessError(
                "A compensation plan is already in force. It starts after the days being replayed, so nothing "
                "would be earned, and replacing a plan that is in use is not something this tool does."
            )
        first_day = timezone.localdate(real_now) - timedelta(days=self.days)
        self.clock = Clock(real_now)
        schedule = self.join_schedule()
        quiet = logging.root.manager.disable
        logging.disable(logging.ERROR)  # the replay triggers hundreds of routine notices
        with ExitStack() as stack:
            stack.callback(logging.disable, quiet)
            stack.enter_context(mock.patch("django.utils.timezone.now", self.clock.now))
            stack.enter_context(override_settings(EMAIL_BACKEND="django.core.mail.backends.dummy.EmailBackend"))
            # No courier is connected in demonstration mode, so no booking is attempted.
            stack.enter_context(mock.patch.object(order_confirmed_registry, "execute_plugins"))
            # Invented orders must never be reported to an advertising account.
            stack.enter_context(mock.patch("core.meta_pixel.dispatch_purchase_event"))
            stack.enter_context(mock.patch("core.meta_pixel.send_purchase_event"))
            self.outbox_floor = OutboxEvent.objects.order_by("-pk").values_list("pk", flat=True).first() or 0
            self.clock.at(first_day, 8, 0)
            self.today = first_day
            self.setup()
            self.create_root()
            for self.day_index in range(self.days):
                self.today = first_day + timedelta(days=self.day_index)
                self.run_day(schedule.get(self.day_index, []))
                if self.day_index % 10 == 9:
                    self.log(f"  day {self.day_index + 1} of {self.days} done ({len(self.ordered)} members, {self.report.orders} orders)")
        return self.finish()

    # ------------------------------------------------------------------ results
    def finish(self) -> Report:
        report = self.report
        report.members = Member.objects.count()
        for row in Commission.objects.values("kind", "status"):
            key = f"{row['kind']} ({row['status']})"
            report.earnings[key] = report.earnings.get(key, 0) + 1
        report.payouts = dict(Counter(PayoutRequest.objects.values_list("status", flat=True)))
        report.problems = ledger_selectors.reconcile() + payouts.reconcile() + pairs.verify()
        report.failed_events = (
            OutboxEvent.objects.filter(pk__gt=self.outbox_floor).exclude(status=OutboxStatus.DONE).count()
        )
        report.admin_username = self.admin.username
        report.ops_username = self.ops.username
        earners = sorted(
            Member.objects.filter(is_root=False).select_related("user"),
            key=lambda m: ledger_selectors.wallet_summary(m)["total_earned"],
            reverse=True,
        )[:6]
        report.logins = [(m.member_id, m.user.username, m.full_name) for m in earners]
        self.stamp_last_logins()
        return report

    def stamp_last_logins(self) -> None:
        """Members who have been around show a recent sign-in, so lists do not look untouched."""
        end = timezone.now()
        for participant in self.ordered:
            user = participant.member.user
            if self.existing and user.pk == self.admin.pk:
                continue  # a real account's sign-in history is not ours to change
            start = user.date_joined
            span = max(int((end - start).total_seconds()), 1)
            User.objects.filter(pk=user.pk).update(
                last_login=start + timedelta(seconds=self.rng.randrange(span))
            )
        if not self.existing:
            User.objects.filter(pk__in=[self.admin.pk, self.ops.pk]).update(last_login=end - timedelta(hours=2))


def new_password() -> str:
    return f"Dora-{secrets.token_urlsafe(9)}-7"
