"""Real parallel transactions against PostgreSQL: one connection per thread."""

import threading

from django.core.cache import cache
from django.db import connection
from django.test import TransactionTestCase, override_settings

from compensation.models import Commission, CommissionRun, RowEntitlement
from compensation.services import orders as comp_orders
from compensation.services.rows import evaluate_member
from core.exceptions import BusinessError
from ledger.selectors import reconcile, wallet_summary
from members.models import Member
from network import services as network
from network.models import BinaryPosition
from orders.models import Order
from payments import refunds
from payments.services import handle_razorpay_webhook_event
from payouts import services as payouts
from tests_platform import factories as f
from tests_platform.test_payouts_payments import payout_ready_member
from tokens import services as tokens
from tokens.selectors import reconcile as reconcile_tokens


def parallel(workers: int, action):
    """Run ``action(i)`` in ``workers`` threads released together. Returns (results, errors)."""
    barrier = threading.Barrier(workers)
    results, errors = [], []

    def run(index):
        try:
            barrier.wait(timeout=30)
            results.append(action(index))
        except Exception as exc:  # collected and asserted by the test
            errors.append(exc)
        finally:
            connection.close()

    threads = [threading.Thread(target=run, args=(i,)) for i in range(workers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert not any(thread.is_alive() for thread in threads), "a worker hung (deadlock?)"
    return results, errors


class ConcurrencyTests(TransactionTestCase):
    def setUp(self):
        cache.clear()  # tables are truncated between tests, cached rows would be stale

    def assert_only_business_errors(self, errors):
        unexpected = [repr(e) for e in errors if not isinstance(e, BusinessError)]
        self.assertEqual(unexpected, [])

    def bare_member(self, root, index):
        """A member record that is not yet placed, to race for a position."""
        user = f.User.objects.create_user(username=f"racer{index}")
        return Member.objects.create(
            user=user, member_id=f"R{index:05d}", referral_code=f"RACE{index:04d}", full_name="Racer",
            email=f"racer{index}@mail.test", mobile=f"97{index:08d}",
        )

    def test_forty_requests_for_one_position_place_exactly_one(self):
        root = f.root_member()
        racers = [self.bare_member(root, i) for i in range(40)]
        results, errors = parallel(40, lambda i: network.place_member(racers[i], root, "L"))
        self.assertEqual((len(results), len(errors)), (1, 39))
        self.assert_only_business_errors(errors)
        self.assertEqual(BinaryPosition.objects.filter(parent=root).count(), 1)
        self.assertEqual(BinaryPosition.objects.get(member=root).child_count, 1)

    def test_simultaneous_registrations_all_get_distinct_positions(self):
        root = f.root_member()
        results, errors = parallel(16, lambda i: f.register(root))
        self.assertEqual([repr(e) for e in errors], [])
        paths = list(BinaryPosition.objects.values_list("path", flat=True))
        self.assertEqual(len(paths), len(set(paths)))
        self.assertEqual(len(paths), 17)
        for position in BinaryPosition.objects.all():
            self.assertEqual(position.child_count, BinaryPosition.objects.filter(parent=position.member).count())

    def test_parallel_withdrawals_cannot_overspend(self):
        member, account, _ = payout_ready_member(500_000)
        config = payouts.get_settings()
        config.max_open_requests = 20
        config.save()
        results, errors = parallel(
            10,
            lambda i: payouts.request_payout(
                member, amount_paise=300_000, bank_account_id=account.pk, idempotency_key=f"p{i}"
            ),
        )
        self.assertEqual(len(results), 1)
        self.assert_only_business_errors(errors)
        summary = wallet_summary(member)
        self.assertEqual((summary["available"], summary["reserved"]), (200_000, 300_000))
        self.assertEqual(reconcile() + payouts.reconcile(), [])

    def test_two_administrators_acting_at_once(self):
        member, account, admin = payout_ready_member()
        other = f.superuser()
        payout = payouts.request_payout(member, amount_paise=100_000, bank_account_id=account.pk, idempotency_key="a")
        actors = [admin, other]
        results, errors = parallel(
            2, lambda i: payouts.act(payout.pk, "reject", actor=actors[i], note="concurrent")
        )
        self.assertEqual((len(results), len(errors)), (1, 1))
        self.assertEqual(wallet_summary(member)["available"], 500_000)

    @override_settings(RAZORPAY_WEBHOOK_SECRET="x")
    def test_same_and_different_webhooks_in_parallel_fulfil_once(self):
        root = f.root_member()
        buyer = f.register(f.register(root, activated=True), activated=True)
        f.active_plan(root.user, referral=[500])
        order, tx = f.pending_order(buyer, f.product("1000.00", stock=5))
        data = {"payload": {"payment": {"entity": {
            "id": "pay_p", "order_id": tx.external_intent_id, "amount": 100_000, "currency": "INR",
            "status": "captured"}}}}
        _, errors = parallel(
            10, lambda i: handle_razorpay_webhook_event(
                event_id=f"evt{i % 3}", event_type="payment.captured", event_data=data
            ),
        )
        self.assertEqual([repr(e) for e in errors], [])
        parallel(6, lambda i: comp_orders.process_paid_order(order.pk))
        f.drain()
        self.assertEqual(Commission.objects.count(), 1)
        self.assertEqual(CommissionRun.objects.count(), 1)
        order.refresh_from_db()
        self.assertEqual(order.order_status, "confirmed")
        self.assertEqual(order.items.get().product.stock_quantity, 4)
        self.assertEqual(reconcile(), [])

    def test_last_unit_is_sold_once(self):
        f.currency()
        item = f.product("100.00", stock=1)
        results, errors = parallel(8, lambda i: f.pending_order(None, item))
        self.assertEqual(len(results), 1, [repr(e) for e in errors])
        self.assertEqual(len(errors), 7)

    def test_parallel_token_redemptions_cannot_overspend(self):
        root = f.root_member()
        member = f.register(root)
        tokens.credit(member, 100, key="seed", description="seed")
        _, errors = parallel(10, lambda i: tokens.debit(member, 30, key=f"d{i}", description="spend"))
        self.assertEqual(len(errors), 7)
        self.assert_only_business_errors(errors)
        self.assertEqual(tokens.ensure_account(member).available, 10)
        self.assertEqual(reconcile_tokens(), [])

    def test_parallel_refunds_cannot_exceed_the_payment(self):
        root = f.root_member()
        order = f.paid_order(f.register(root), f.product("1000.00"))
        results, errors = parallel(
            6,
            lambda i: refunds.request_refund(
                order, amount_paise=40_000, reason="race", key=f"r{i}", method="manual", manual_reference="UTR0000"
            ),
        )
        self.assertEqual(len(results), 2)
        self.assert_only_business_errors(errors)
        self.assertEqual(refunds.refundable_paise(Order.objects.get(pk=order.pk)), 20_000)

    def test_parallel_row_evaluation_grants_one_reward(self):
        root = f.root_member()
        f.register(root, activated=True)
        f.register(root, activated=True)
        f.active_plan(
            root.user,
            rows=[{"row_number": 1, "criterion": "activated", "reward_type": "cash", "reward_amount": 1_000}],
        )
        _, errors = parallel(8, lambda i: evaluate_member(root))
        self.assertEqual([repr(e) for e in errors], [])
        self.assertEqual(RowEntitlement.objects.count(), 1)
        self.assertEqual(wallet_summary(root)["pending"], 1_000)
