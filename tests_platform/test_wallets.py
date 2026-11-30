from datetime import timedelta

from django.db import DatabaseError, IntegrityError, connection, transaction
from django.test import TestCase, override_settings
from django.utils import timezone

from core.exceptions import BusinessError
from core.money import apply_bps, format_inr, prorate, to_paise
from ledger import adjustments, services as ledger
from ledger.models import AccountKind, EntryType, JournalEntry, JournalLine, LedgerAccount
from ledger.selectors import reconcile, wallet_summary
from orders.models import Order
from tests_platform import factories as f
from tokens import selectors as token_selectors
from tokens import services as tokens


class MoneyTests(TestCase):
    def test_conversion_is_exact(self):
        from decimal import Decimal

        self.assertEqual(to_paise(Decimal("1234.56")), 123456)
        with self.assertRaises(ValueError):
            to_paise(Decimal("0.001"))
        with self.assertRaises(TypeError):
            to_paise(1.5)

    def test_rates_round_down_and_prorate_never_exceeds_total(self):
        self.assertEqual(apply_bps(999, 500), 49)
        self.assertEqual(prorate(100, 1, 3), 33)
        self.assertEqual(prorate(100, 5, 3), 100)
        self.assertEqual(format_inr(12345678901), "₹12,34,56,789.01")


class LedgerTests(TestCase):
    def setUp(self):
        self.root = f.root_member()
        self.member = f.register(self.root)

    def balances(self):
        s = wallet_summary(self.member)
        return s["pending"], s["available"], s["reserved"], s["recoverable"]

    def test_earning_lifecycle_and_recovery_of_withdrawn_money(self):
        f.give_cash(self.member, 10_000)
        ledger.reserve_for_payout(self.member, 8_000, key="r", description="reserve")
        # The sale is refunded after 8,000 of the 10,000 left the wallet.
        ledger.reverse_earning(
            self.member, 10_000, released=True, expense_kind=AccountKind.COMMISSION_EXPENSE,
            key="rev", description="refund",
        )
        self.assertEqual(self.balances(), (0, 0, 8_000, 8_000))
        # The next release repays the debt first.
        f.give_cash(self.member, 9_000)
        self.assertEqual(self.balances(), (0, 1_000, 8_000, 0))
        self.assertEqual(reconcile(), [])

    def test_wallet_cannot_be_overdrawn(self):
        f.give_cash(self.member, 500)
        with self.assertRaises(ledger.InsufficientFunds):
            ledger.reserve_for_payout(self.member, 501, key="x", description="too much")
        self.assertFalse(JournalEntry.objects.filter(idempotency_key="x").exists())
        account = LedgerAccount.objects.get(member=self.member, kind=AccountKind.MEMBER_AVAILABLE)
        with self.assertRaises(IntegrityError), transaction.atomic():
            LedgerAccount.objects.filter(pk=account.pk).update(balance_paise=-1)

    def test_repeated_key_posts_once(self):
        f.give_cash(self.member, 1_000)
        first = ledger.reserve_for_payout(self.member, 100, key="same", description="a")
        again = ledger.reserve_for_payout(self.member, 100, key="same", description="a")
        self.assertEqual(first.pk, again.pk)
        self.assertEqual(self.balances()[1:3], (900, 100))
        with self.assertRaises(BusinessError):
            ledger.reserve_for_payout(self.root, 100, key="same", description="other member")

    def test_history_cannot_be_changed(self):
        f.give_cash(self.member, 1_000)
        line = JournalLine.objects.first()
        for operation in (
            lambda: JournalLine.objects.filter(pk=line.pk).update(amount_paise=1),
            lambda: JournalLine.objects.filter(pk=line.pk).delete(),
            lambda: JournalEntry.objects.filter(pk=line.entry_id).update(description="edited"),
        ):
            with self.assertRaises(DatabaseError), transaction.atomic():
                operation()

    def test_database_refuses_an_unbalanced_entry(self):
        account = ledger.member_account(self.member, AccountKind.MEMBER_AVAILABLE)
        with self.assertRaisesMessage(DatabaseError, "does not balance"), transaction.atomic():
            entry = JournalEntry.objects.create(
                entry_type=EntryType.ADJUSTMENT, idempotency_key="bad", amount_paise=100, description="bad"
            )
            JournalLine.objects.create(
                entry=entry, account=account, direction="C", amount_paise=100, balance_after_paise=100
            )
            with connection.cursor() as cursor:
                cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")

    def test_reconciliation_detects_a_tampered_balance(self):
        f.give_cash(self.member, 1_000)
        LedgerAccount.objects.filter(member=self.member, kind=AccountKind.MEMBER_AVAILABLE).update(balance_paise=5_000)
        self.assertEqual(len(reconcile()), 1)


class AdjustmentTests(TestCase):
    def setUp(self):
        self.root = f.root_member()
        self.member = f.register(self.root)
        self.admin = f.superuser()

    def request(self, **kwargs):
        data = {"wallet": "cash", "amount": 5_000, "reason": "Goodwill credit", "key": "k1", "actor": self.admin}
        data.update(kwargs)
        return adjustments.request_adjustment(self.member, **data)

    def test_adjustment_posts_once_with_audit(self):
        from audit.models import AuditLog

        first, again = self.request(), self.request()
        self.assertEqual(first.pk, again.pk)
        self.assertEqual(wallet_summary(self.member)["available"], 5_000)
        self.assertTrue(AuditLog.objects.filter(action="wallet.adjustment_applied").exists())

    @override_settings(ADJUSTMENT_SECOND_APPROVAL_PAISE=1_000)
    def test_large_adjustment_needs_a_second_person(self):
        pending = self.request()
        self.assertEqual(pending.status, "requested")
        self.assertEqual(wallet_summary(self.member)["available"], 0)
        with self.assertRaises(BusinessError):
            adjustments.decide(pending, approve=True, actor=self.admin)
        adjustments.decide(pending, approve=True, actor=f.superuser())
        self.assertEqual(wallet_summary(self.member)["available"], 5_000)

    def test_nobody_adjusts_their_own_wallet(self):
        with self.assertRaises(BusinessError):
            self.request(actor=self.member.user)


class TokenTests(TestCase):
    def setUp(self):
        self.root = f.root_member()
        self.member = f.register(self.root)

    def balance(self):
        data = token_selectors.summary(self.member)
        return data["available"], data["reserved"]

    def test_tokens_are_not_cash(self):
        tokens.credit(self.member, 100, key="a", description="promo")
        self.assertEqual(wallet_summary(self.member)["available"], 0)
        self.assertEqual(self.balance(), (100, 0))

    def test_debit_cannot_go_negative_and_credit_is_idempotent(self):
        tokens.credit(self.member, 50, key="a", description="promo")
        tokens.credit(self.member, 50, key="a", description="promo")
        with self.assertRaises(tokens.InsufficientTokens):
            tokens.debit(self.member, 51, key="d", description="too much")
        self.assertEqual(self.balance(), (50, 0))

    def test_expiry_takes_oldest_unspent_lot_and_keeps_history(self):
        past = timezone.now() - timedelta(days=1)
        tokens.credit(self.member, 30, key="old", description="expiring", expires_at=past)
        tokens.credit(self.member, 20, key="new", description="permanent")
        self.assertEqual(tokens.expire_due(), 30)
        self.assertEqual(tokens.expire_due(), 0)
        self.assertEqual(self.balance(), (20, 0))
        self.assertEqual(token_selectors.summary(self.member)["expired"], 30)
        self.assertEqual(token_selectors.reconcile(), [])

    def test_spent_tokens_are_not_clawed_below_zero(self):
        entry = tokens.credit(self.member, 40, key="a", description="reward")
        tokens.debit(self.member, 30, key="b", description="spent")
        reversal = tokens.reverse_credit(entry, key="c", description="reversed")
        self.assertEqual(reversal.available_delta, -10)
        self.assertEqual(self.balance(), (0, 0))
        self.assertEqual(token_selectors.reconcile(), [])


class TokenCheckoutTests(TestCase):
    def setUp(self):
        self.root = f.root_member()
        self.member = f.register(self.root)
        policy = tokens.get_policy()
        policy.redemption_enabled, policy.paise_per_token, policy.max_order_share_bps = True, 100, 5_000
        policy.save()
        tokens.credit(self.member, 1_000, key="a", description="promo")
        self.item = f.product("400.00", token_redeemable=True)

    def test_redeem_then_refund_returns_tokens_proportionally(self):
        from payments import refunds

        order = f.paid_order(self.member, self.item, token_units=200)
        self.assertEqual(str(order.total_amount), "200.00")
        self.assertEqual(token_selectors.summary(self.member)["available"], 800)
        admin = f.superuser()
        for key, expected in (("r1", 900), ("r2", 1_000)):
            refunds.request_refund(
                order, amount_paise=10_000, reason="Damaged", key=key, method="manual",
                manual_reference="UTR12345", actor=admin,
            )
            self.assertEqual(token_selectors.summary(self.member)["available"], expected)
        self.assertEqual(token_selectors.reconcile(), [])

    def test_checkout_offers_tokens_and_the_order_shows_the_discount(self):
        from django.urls import reverse

        self.client.force_login(self.member.user)
        self.client.post(reverse("cart:add"), {"product_id": self.item.pk, "quantity": 1})
        page = self.client.get(reverse("checkout:checkout"))
        self.assertContains(page, 'name="token_units"')
        self.assertContains(page, 'max="200"')
        response = self.client.post(
            reverse("checkout:place-order"),
            {"gateway_key": "cod", "idempotency_key": "tokens-ui-1", "token_units": "200", "guest_name": "Token Buyer",
             "guest_email": self.member.email, "guest_phone": "9123456789", "guest_address_line1": "Some Street",
             "guest_address_line2": "Aluva H.O", "guest_city": "Kochi", "guest_state": "Kerala", "guest_pincode": "682001"},
        )
        self.assertEqual(response.status_code, 302)
        order = Order.objects.get(idempotency_key="tokens-ui-1")
        self.assertGreater(order.token_discount, 0)
        self.assertEqual(order.total_amount, order.subtotal - order.token_discount + order.delivery_charge)
        self.assertContains(self.client.get(reverse("orders:detail", args=[order.pk])), "Loyalty tokens")
        self.assertContains(self.client.get(reverse("accounts:customer-invoice", args=[order.pk])), "Loyalty tokens")

    def test_limit_is_enforced_server_side(self):
        with self.assertRaisesMessage(BusinessError, "up to 200 tokens"):
            f.pending_order(self.member, self.item, token_units=201)
        self.assertEqual(token_selectors.summary(self.member)["available"], 1_000)

    def test_cancelled_order_releases_reservation(self):
        from orders.services import transition_order_status

        order, _ = f.pending_order(self.member, self.item, token_units=200)
        transition_order_status(order=order, new_status="cancelled")
        self.assertEqual(token_selectors.summary(self.member)["available"], 1_000)
        self.assertEqual(token_selectors.reconcile(), [])
