import hashlib
import hmac
import json
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import DatabaseError, transaction
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from compensation.models import Commission
from core.exceptions import BusinessError
from events import services as events
from events.models import OutboxEvent
from ledger.selectors import reconcile, wallet_summary
from members.models import Member
from orders.models import Order
from payments import razorpay, refunds
from payments.models import PaymentTransaction, Refund
from payments.services import confirm_payment_success, process_payment, record_cod_collection
from payouts import services as payouts
from payouts.models import PayoutEvent
from tests_platform import factories as f


def pdf(name="proof.pdf", body=b"%PDF-1.4 proof"):
    return SimpleUploadedFile(name, body, content_type="application/pdf")


def payout_ready_member(cash: int = 500_000):
    root = f.root_member() if not Member.objects.filter(is_root=True).exists() else Member.objects.get(is_root=True)
    member = f.register(root, activated=True)
    Member.objects.filter(pk=member.pk).update(kyc_status="verified", email_verified_at=timezone.now())
    member.refresh_from_db()
    admin = f.superuser()
    account = payouts.add_bank_account(
        member, holder_name="Member Holder", bank_name="Test Bank", account_number="123456789012", ifsc="TEST0001234"
    )
    payouts.review_bank_account(account, approve=True, actor=admin)
    config = payouts.get_settings()
    config.enabled, config.min_paise = True, 10_000
    config.save()
    f.give_cash(member, cash)
    return member, account, admin


class PayoutTests(TestCase):
    def setUp(self):
        self.member, self.account, self.admin = payout_ready_member()

    def request(self, amount=300_000, key="k1"):
        return payouts.request_payout(
            self.member, amount_paise=amount, bank_account_id=self.account.pk, idempotency_key=key
        )

    def balances(self):
        s = wallet_summary(self.member)
        return s["available"], s["reserved"], s["total_withdrawn"]

    def to_processing(self, payout):
        for action in ("review", "approve", "process"):
            payout = payouts.act(payout.pk, action, actor=self.admin)
        return payout

    def settle(self, payout, utr="UTR123456", proof=None, actor=None):
        return payouts.settle(
            payout.pk, method="neft", utr=utr, settled_on=timezone.localdate(), proof=proof or pdf(),
            actor=actor or self.admin,
        )

    def test_request_reserves_money_atomically(self):
        payout = self.request()
        self.assertEqual(self.balances(), (200_000, 300_000, 0))
        self.assertEqual(payout.net_paise, 300_000)
        with self.assertRaises(BusinessError):
            self.request(300_000, "k2")  # open request limit and insufficient balance
        self.assertEqual(self.request().pk, payout.pk)  # same key, same request
        with self.assertRaises(BusinessError):
            self.request(100_000, "k1")

    def test_failed_validation_reserves_nothing(self):
        for amount in (5_000, 600_000, 0, -1):
            with self.assertRaises(BusinessError):
                self.request(amount, f"bad{amount}")
        self.assertEqual(self.balances(), (500_000, 0, 0))

    def test_eligibility_gates(self):
        Member.objects.filter(pk=self.member.pk).update(kyc_status="pending")
        self.member.refresh_from_db()
        with self.assertRaisesMessage(BusinessError, "identity verification"):
            self.request()

    def test_rejection_releases_exactly_once(self):
        payout = self.request()
        payouts.act(payout.pk, "reject", actor=self.admin, note="Bank name mismatch")
        self.assertEqual(self.balances(), (500_000, 0, 0))
        for action in ("reject", "review", "approve"):
            with self.assertRaises(BusinessError):
                payouts.act(payout.pk, action, actor=self.admin, note="again")
        self.assertEqual(self.balances(), (500_000, 0, 0))
        self.assertEqual(payouts.reconcile(), [])

    def test_approval_is_not_payment_and_paid_needs_evidence(self):
        payout = self.request()
        payouts.act(payout.pk, "review", actor=self.admin)
        payout = payouts.act(payout.pk, "approve", actor=self.admin)
        self.assertEqual((payout.status, self.balances()), ("approved", (200_000, 300_000, 0)))
        with self.assertRaises(BusinessError):
            self.settle(payout)  # not yet processing
        payouts.act(payout.pk, "process", actor=self.admin)
        with self.assertRaises(BusinessError):
            self.settle(payout, utr="")
        with self.assertRaises(BusinessError):
            self.settle(payout, proof=pdf(body=b"MZ not a document"))
        self.settle(payout)
        self.assertEqual(self.balances(), (200_000, 0, 300_000))
        with self.assertRaises(BusinessError):
            self.settle(payout, utr="UTR999999")
        self.assertEqual(self.balances(), (200_000, 0, 300_000))
        self.assertEqual(payouts.reconcile() + reconcile(), [])

    def test_bank_failure_keeps_money_reserved_for_retry(self):
        payout = self.to_processing(self.request())
        payout = payouts.act(payout.pk, "bank_failed", actor=self.admin, note="IMPS returned")
        self.assertEqual((payout.status, self.balances()), ("approved", (200_000, 300_000, 0)))

    def test_same_bank_reference_cannot_pay_two_requests(self):
        config = payouts.get_settings()
        config.max_open_requests = 2
        config.save()
        first, second = self.to_processing(self.request(100_000, "a")), self.to_processing(self.request(100_000, "b"))
        self.settle(first)
        with self.assertRaisesMessage(BusinessError, "already recorded"):
            self.settle(second)

    def test_charges_are_split_in_the_ledger(self):
        config = payouts.get_settings()
        config.fee_flat_paise, config.tax_bps = 1_000, 500
        config.save()
        payout = self.to_processing(self.request(100_000))
        self.assertEqual((payout.fee_paise, payout.tax_paise, payout.net_paise), (1_000, 5_000, 94_000))
        self.settle(payout)
        self.assertEqual(reconcile(), [])

    def test_member_can_cancel_only_before_review_and_only_their_own(self):
        payout = self.request()
        other = f.register(self.member)
        with self.assertRaises(BusinessError):
            payouts.cancel_by_member(payout.pk, other)
        payouts.cancel_by_member(payout.pk, self.member)
        self.assertEqual(self.balances(), (500_000, 0, 0))

    def test_staff_cannot_process_their_own_withdrawal(self):
        payout = self.request()
        with self.assertRaises(BusinessError):
            payouts.act(payout.pk, "review", actor=self.member.user)

    @override_settings(PAYOUT_REQUIRE_SECOND_APPROVER=True)
    def test_second_person_for_settlement(self):
        payout = self.to_processing(self.request())
        with self.assertRaises(BusinessError):
            self.settle(payout)
        self.settle(payout, actor=f.superuser())

    def test_history_is_permanent_and_account_numbers_are_encrypted(self):
        payout = self.request()
        with self.assertRaises(DatabaseError), transaction.atomic():
            PayoutEvent.objects.filter(payout=payout).delete()
        self.assertNotIn("123456789012", self.account.account_encrypted)
        self.assertEqual(self.account.account_last4, "9012")


@override_settings(RAZORPAY_KEY_ID="rzp_test_k", RAZORPAY_KEY_SECRET="s", RAZORPAY_WEBHOOK_SECRET="whsec")
class PaymentIntegrityTests(TestCase):
    def setUp(self):
        self.root = f.root_member()
        self.buyer = f.register(f.register(self.root, activated=True), activated=True)
        f.active_plan(self.root.user, referral=[500])
        self.item = f.product("1000.00")

    def test_underpayment_after_cart_change_is_not_fulfilled(self):
        """Regression: pay an old, cheaper provider order after the cart grew."""
        order, stale = f.pending_order(self.buyer, self.item)
        Order.objects.filter(pk=order.pk).update(total_amount="3000.00")
        confirm_payment_success(payment_transaction=stale, external_transaction_id="pay_cheap")
        f.drain()
        order.refresh_from_db()
        stale.refresh_from_db()
        self.assertEqual(order.order_status, "paid_unfulfilled")
        self.assertIsNone(order.paid_at)
        self.assertIn("amount differs", stale.metadata["needs_refund"])
        self.assertFalse(Commission.objects.exists())

    def test_duplicate_payment_is_flagged_and_refunding_it_keeps_the_sale(self):
        order = f.paid_order(self.buyer, self.item)
        second = PaymentTransaction.objects.create(
            order=order, gateway_key="razorpay_upi", amount=order.total_amount, currency=order.currency,
            external_intent_id="order_dup",
        )
        confirm_payment_success(payment_transaction=second, external_transaction_id="pay_dup")
        second.refresh_from_db()
        self.assertEqual(second.metadata["needs_refund"], "duplicate payment")
        refunds.request_refund(
            order, amount_paise=100_000, reason="Paid twice", key="dup", method="manual",
            manual_reference="UTR5555", transaction_id=second.pk,
        )
        f.drain()
        order.refresh_from_db()
        self.assertEqual(order.payment_state, "captured")
        self.assertEqual(Commission.objects.get().reversed_paise, 0)

    def test_webhook_delivered_ten_times_has_one_effect(self):
        order, tx = f.pending_order(self.buyer, self.item)
        body = json.dumps(
            {"event": "payment.captured", "payload": {"payment": {"entity": {
                "id": "pay_1", "order_id": tx.external_intent_id, "amount": 100_000, "currency": "INR",
                "status": "captured"}}}}
        ).encode()
        signature = hmac.new(b"whsec", body, hashlib.sha256).hexdigest()
        for attempt in range(10):
            response = self.client.post(
                reverse("payments:razorpay-webhook"), body, content_type="application/json",
                headers={"X-Razorpay-Signature": signature, "X-Razorpay-Event-Id": f"evt_{attempt % 2}"},
            )
            self.assertEqual(response.status_code, 200)
        f.drain()
        self.assertEqual(Commission.objects.count(), 1)
        self.assertEqual(order.inventory_movements.count(), 1)

    @patch("payments.razorpay.create_order", side_effect=razorpay.GatewayError("timeout"))
    def test_provider_timeout_leaves_no_payment_and_no_reservation(self, _):
        order, tx = f.pending_order(self.buyer, self.item)
        tx.delete()
        with self.assertRaises(razorpay.GatewayError):
            process_payment(order=order, gateway_key="razorpay_upi", payment_data={})
        self.assertEqual(order.payment_transactions.get().status, "failed")
        self.assertFalse(order.stock_reservations.filter(status="reserved").exists())

    def razorpay_refund(self, order, key="x"):
        return refunds.request_refund(
            order, amount_paise=100_000, reason="Return", key=key, method="razorpay"
        )

    def test_initiated_refund_is_not_complete_until_processed(self):
        order = f.paid_order(self.buyer, self.item)
        with patch("payments.razorpay.fetch_refunds", return_value=[]), patch(
            "payments.razorpay.create_refund", return_value={"id": "rfnd_1", "status": "pending"}
        ), self.captureOnCommitCallbacks(execute=True):
            refund = self.razorpay_refund(order)
        refund.refresh_from_db()
        order.refresh_from_db()
        self.assertEqual((refund.status, order.payment_state), ("initiated", "captured"))
        self.assertTrue(refunds.apply_provider_event("refund.processed", {"id": "rfnd_1", "amount": 100_000}))
        refunds.apply_provider_event("refund.processed", {"id": "rfnd_1", "amount": 100_000})
        f.drain()
        order.refresh_from_db()
        self.assertEqual(order.payment_state, "refunded")
        self.assertEqual(Commission.objects.get().reversed_paise, 0)  # income is final: a refund takes none of it back

    def test_retry_after_timeout_adopts_the_existing_provider_refund(self):
        order = f.paid_order(self.buyer, self.item)
        with patch("payments.razorpay.fetch_refunds", side_effect=razorpay.GatewayError("timeout")):
            with self.captureOnCommitCallbacks(execute=True):
                refund = self.razorpay_refund(order)
        refund.refresh_from_db()
        self.assertEqual((refund.status, refund.last_error), ("requested", "timeout"))
        existing = {"id": "rfnd_9", "receipt": refund.reference, "status": "processed"}
        with patch("payments.razorpay.fetch_refunds", return_value=[existing]), patch(
            "payments.razorpay.create_refund"
        ) as create:
            refunds.submit_to_provider(refund.pk)
        create.assert_not_called()
        self.assertEqual(Refund.objects.get().status, "processed")

    def test_cod_is_unpaid_until_cash_is_recorded(self):
        from orders.services import transition_order_status

        order, tx = f.pending_order(self.buyer, self.item)
        tx.gateway_key = "cod"
        tx.save()
        for status in ("placed_cod", "confirmed", "delivered"):
            transition_order_status(order=order, new_status=status, force=True)
        f.drain()
        order.refresh_from_db()
        self.assertEqual((order.payment_state, order.paid_at), ("unpaid", None))
        self.assertFalse(Commission.objects.exists())
        record_cod_collection(order, reference="REMIT-001", actor=self.root.user)
        f.drain()
        self.assertEqual(Commission.objects.count(), 1)

        # Cash was never taken online, so the refund screen starts on the manual method.
        self.client.force_login(f.superuser())
        page = self.client.get(reverse("dashboard:order-money", args=[order.pk]))
        refund = next(
            action for block in page.context["blocks"] if block["type"] == "forms"
            for action in block["forms"] if action.title == "Refund"
        )
        self.assertEqual(refund.form["method"].value(), "manual")


class ReconcileCommandTests(TestCase):
    def test_passes_on_consistent_books_and_fails_on_dead_background_work(self):
        from io import StringIO

        from django.core.management import call_command
        from django.core.management.base import CommandError

        payout_ready_member()
        f.drain()
        out = StringIO()
        call_command("reconcile", stdout=out)
        self.assertIn("reconcile", out.getvalue())
        OutboxEvent.objects.create(event_type="x", handler="y", dedupe_key="z", status="dead")
        with self.assertRaises(CommandError):
            call_command("reconcile", stdout=StringIO(), stderr=StringIO())


class OutboxTests(TestCase):
    def test_failed_handler_is_retried_then_parked_and_can_be_requeued(self):
        calls = []

        @events.subscribe("test.fails")
        def explode(payload):
            calls.append(1)
            raise RuntimeError("boom")

        with transaction.atomic():
            events.publish("test.fails", {}, dedupe_key="one")
            events.publish("test.fails", {}, dedupe_key="one")
        event = OutboxEvent.objects.get(event_type="test.fails")
        for _ in range(events.MAX_ATTEMPTS):
            OutboxEvent.objects.filter(pk=event.pk).update(next_attempt_at=timezone.now())
            events.process_event(event.pk)
        event.refresh_from_db()
        self.assertEqual((event.status, len(calls)), ("dead", events.MAX_ATTEMPTS))
        events.requeue(event)
        event.refresh_from_db()
        self.assertEqual(event.status, "pending")

    def test_broker_outage_does_not_lose_or_break_anything(self):
        root = f.root_member()
        with patch("events.tasks.process_event_task.delay", side_effect=ConnectionError("redis down")):
            with self.captureOnCommitCallbacks(execute=True):
                f.register(root)
        self.assertTrue(OutboxEvent.objects.filter(status="pending").exists())
        f.drain()
        self.assertFalse(OutboxEvent.objects.filter(status="pending").exists())

    def test_rolled_back_business_change_publishes_nothing(self):
        root = f.root_member()
        f.drain()
        before = OutboxEvent.objects.count()
        with self.assertRaises(RuntimeError), transaction.atomic():
            f.register(root)
            raise RuntimeError("crash before commit")
        self.assertEqual((OutboxEvent.objects.count(), Member.objects.count()), (before, 1))
