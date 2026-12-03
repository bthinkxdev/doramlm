"""
The three incomes: joining bonus, row-based pair income and repurchase referral commission,
and the activation by purchase that triggers them.
"""

import importlib
from datetime import datetime, timedelta
from decimal import Decimal

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from compensation.models import (
    Commission,
    CommissionKind,
    PairCompletion,
    PairCounter,
    PairCredit,
    PairSettlement,
    PairStatus,
    PlanVersion,
    ProductCompensation,
    PurchaseActivation,
)
from compensation.pair_math import next_monday, row_counts, week_start
from compensation.selectors import joining_summary, pair_summary, purchase_summary, repurchase_summary
from compensation.services import earnings, orders, pairs, plans
from compensation.services.earnings import first_of_next_month, referral_available_at
from core.exceptions import BusinessError
from ledger.selectors import reconcile, wallet_summary
from members.services import activate
from network import services as network
from orders.services import transition_order_status
from payments import refunds
from tests_platform import factories as f

RATES = [500, 400, 300, 200, 100]
INCOME = dict(
    referral=RATES,
    referral_repurchase_only=True,
    referral_settlement="monthly",
    joining_enabled=True,
    joining_bonus_paise=10_000,
    pair_enabled=True,
    pair_rate_paise=10_000,
    pair_weekly_cap=50,
)


def place(root, parent, side, **overrides):
    """Register a member sponsored by ``root`` and placed in an exact position."""
    return f.register(root, parent_code=parent.referral_code, side=side, **overrides)


def activate_now(*members):
    """Activate each member the real way: a first order that reaches the minimum, counted by the worker."""
    for member in members:
        member.refresh_from_db()
        assert not member.activated_at, "activate_now is for members who have not bought yet"
        f.paid_order(member, f.product("1000.00"))
    f.drain()


def refund(order, paise, key, actor):
    refunds.request_refund(
        order, amount_paise=paise, reason="Returned", key=key, method="manual", manual_reference="UTR998877", actor=actor
    )
    f.drain()


def pay_week(today=None):
    """Run the Monday settlement as if today were the first Monday after the current week."""
    return pairs.run_settlement(today or next_monday(timezone.localdate()))


class ActivationAndJoiningTests(TestCase):
    def setUp(self):
        self.root = f.root_member()
        self.admin = self.root.user
        self.sponsor = f.register(self.root, activated=True)
        self.item = f.product("1000.00")

    def new_member(self):
        return f.register(self.sponsor)

    def test_a_first_order_at_the_minimum_activates_and_pays_the_sponsor_at_once(self):
        f.active_plan(self.admin, **INCOME)
        member = self.new_member()
        self.assertFalse(member.is_activated)
        order = f.paid_order(member, self.item)
        member.refresh_from_db()
        self.assertTrue(member.is_activated)
        self.assertEqual(PurchaseActivation.objects.get(member=member).order_id, order.pk)

        bonus = Commission.objects.get(kind=CommissionKind.JOINING)
        self.assertEqual((bonus.beneficiary_id, bonus.amount_paise, bonus.source_member_id), (self.sponsor.pk, 10_000, member.pk))
        wallet = wallet_summary(self.sponsor)
        self.assertEqual((wallet["available"], wallet["pending"]), (10_000, 0))
        self.assertEqual(reconcile(), [])

    def test_the_bonus_is_paid_once_however_often_the_order_is_processed_or_the_member_buys(self):
        f.active_plan(self.admin, **INCOME)
        member = self.new_member()
        order = f.paid_order(member, self.item)
        for _ in range(3):
            orders.process_paid_order(order.pk)
        f.paid_order(member, self.item)
        self.assertEqual(Commission.objects.filter(kind=CommissionKind.JOINING).count(), 1)
        self.assertEqual(wallet_summary(self.sponsor)["available"], 10_000)

    def test_a_smaller_order_does_not_activate_and_orders_are_not_added_together(self):
        f.active_plan(self.admin, **INCOME)
        member = self.new_member()
        small = f.product("600.00")
        f.paid_order(member, small)
        f.paid_order(member, small)
        member.refresh_from_db()
        self.assertFalse(member.is_activated)
        self.assertFalse(Commission.objects.filter(kind=CommissionKind.JOINING).exists())
        f.paid_order(member, self.item)
        member.refresh_from_db()
        self.assertTrue(member.is_activated)
        self.assertEqual(Commission.objects.filter(kind=CommissionKind.JOINING).count(), 1)

    def test_the_minimum_comes_from_the_shop_settings(self):
        f.active_plan(self.admin, **INCOME)
        f.set_activation_minimum("2000")
        member = self.new_member()
        f.paid_order(member, self.item)
        member.refresh_from_db()
        self.assertFalse(member.is_activated)
        f.paid_order(member, self.item, quantity=2)
        member.refresh_from_db()
        self.assertTrue(member.is_activated)

    def test_a_minimum_of_zero_leaves_activation_to_staff(self):
        f.active_plan(self.admin, **INCOME)
        f.set_activation_minimum("0")
        member = self.new_member()
        f.paid_order(member, self.item, quantity=5)
        member.refresh_from_db()
        self.assertFalse(member.is_activated)
        self.assertFalse(Commission.objects.filter(kind=CommissionKind.JOINING).exists())

    def test_without_an_active_plan_the_member_is_activated_but_nothing_is_paid_ever(self):
        member = self.new_member()
        f.paid_order(member, self.item)
        member.refresh_from_db()
        self.assertTrue(member.is_activated)
        f.active_plan(self.admin, **INCOME)
        f.paid_order(member, self.item)
        self.assertFalse(Commission.objects.filter(kind=CommissionKind.JOINING).exists())

    def test_a_sponsor_who_is_not_activated_is_skipped_and_the_reason_is_kept(self):
        f.active_plan(self.admin, **INCOME)
        sponsor = f.register(self.root)  # registered, never activated
        order = f.paid_order(f.register(sponsor), self.item)
        self.assertFalse(Commission.objects.filter(kind=CommissionKind.JOINING).exists())
        self.assertIn("not activated", str(order.commission_run.skipped))

    def test_staff_activation_pays_no_joining_bonus(self):
        f.active_plan(self.admin, **INCOME)
        member = self.new_member()
        activate(member, reason="test")
        f.drain()
        self.assertFalse(Commission.objects.filter(kind=CommissionKind.JOINING).exists())

    def test_the_bonus_stays_when_the_activating_order_is_refunded_or_cancelled(self):
        f.active_plan(self.admin, **INCOME)
        refunded, cancelled = self.new_member(), self.new_member()
        full = f.paid_order(refunded, self.item)
        refund(full, 100_000, "full", self.admin)
        transition_order_status(order=f.paid_order(cancelled, self.item), new_status="cancelled", force=True)
        f.drain()
        bonuses = Commission.objects.filter(kind=CommissionKind.JOINING)
        self.assertEqual((bonuses.count(), sum(b.reversed_paise for b in bonuses)), (2, 0))
        self.assertEqual(wallet_summary(self.sponsor)["available"], 20_000)
        self.assertEqual(reconcile(), [])

    def test_the_bonus_is_listed_for_the_sponsor(self):
        f.active_plan(self.admin, **INCOME)
        f.paid_order(self.new_member(), self.item)
        self.assertEqual(joining_summary(self.sponsor), {"count": 1, "earned_paise": 10_000})


class PairFixture:
    """A plan that pays only pairs: a joining bonus to the sponsor would blur what the wallet assertions measure."""

    plan_overrides: dict = {}

    def setUp(self):
        self.root = f.root_member()
        self.admin = self.root.user
        self.plan = f.active_plan(
            self.admin,
            **{**INCOME, "referral": None, "referral_repurchase_only": False, "joining_enabled": False, **self.plan_overrides},
        )


class PairTests(PairFixture, TestCase):
    def tree(self):
        """root with left child L, right child R and the four positions under them."""
        self.left = place(self.root, self.root, "L")
        self.right = place(self.root, self.root, "R")
        self.ll = place(self.root, self.left, "L")
        self.lr = place(self.root, self.left, "R")
        self.rl = place(self.root, self.right, "L")
        self.rr = place(self.root, self.right, "R")

    def counters(self, member):
        return {c.row: (c.left, c.right) for c in PairCounter.objects.filter(member=member)}

    def pairs_of(self, member):
        return pair_summary(member)["pairs"]

    def test_one_on_each_side_in_the_same_row_is_a_pair(self):
        self.tree()
        activate_now(self.left)
        self.assertEqual(self.pairs_of(self.root), 0)
        activate_now(self.right)
        self.assertEqual(self.pairs_of(self.root), 1)
        self.assertEqual(self.counters(self.root), {1: (1, 1)})

    def test_a_member_activated_by_staff_without_a_purchase_does_not_count(self):
        self.tree()
        activate_now(self.left)
        activate(self.right, reason="test")
        f.drain()
        pairs.record_activation(self.right)
        self.assertEqual(self.pairs_of(self.root), 0)
        self.assertEqual(self.counters(self.root), {1: (1, 0)})

    def test_people_in_different_rows_do_not_pair(self):
        self.tree()
        activate_now(self.left, self.rl)  # left in row 1, right side in row 2
        self.assertEqual(self.pairs_of(self.root), 0)
        self.assertEqual(self.counters(self.root), {1: (1, 0), 2: (0, 1)})
        activate_now(self.ll)  # row 2 on the left now meets row 2 on the right
        self.assertEqual(self.pairs_of(self.root), 1)

    def test_a_row_below_pairs_for_every_ancestor_it_sits_under(self):
        self.tree()
        activate_now(self.ll, self.lr, self.rl, self.rr)
        self.assertEqual(self.counters(self.root), {2: (2, 2)})
        self.assertEqual(self.pairs_of(self.root), 2)
        # Under the left child, LL and LR are both on the same side of nobody: they are row 1 left and right.
        self.assertEqual(self.counters(self.left), {1: (1, 1)})
        self.assertEqual(self.pairs_of(self.left), 1)
        self.assertEqual(self.pairs_of(self.right), 1)

    def test_an_extra_person_on_one_side_waits_for_a_partner_in_the_same_row(self):
        self.tree()
        activate_now(self.ll, self.lr, self.rl)
        self.assertEqual(self.pairs_of(self.root), 1)
        row = pair_summary(self.root)["rows"][0]
        self.assertEqual((row["alone"], row["alone_side"]), (1, "left"))
        activate_now(self.rr)
        self.assertEqual(self.pairs_of(self.root), 2)

    def test_people_who_are_not_activated_do_not_count_and_counting_is_once(self):
        self.tree()
        activate_now(self.left)
        self.assertEqual(self.counters(self.root), {1: (1, 0)})
        member = type(self.left).objects.get(pk=self.left.pk)
        self.assertEqual(pairs.record_activation(member), 0)
        self.assertEqual(self.counters(self.root), {1: (1, 0)})
        self.assertEqual(pairs.verify(), [])

    def test_a_pair_is_paid_on_the_next_monday_not_before(self):
        self.tree()
        activate_now(self.left, self.right)
        self.assertEqual(pay_week(week_start(timezone.localdate())), 0)  # completed after this Monday began
        self.assertEqual(wallet_summary(self.root)["available"], 0)
        self.assertEqual(pay_week(), 1)
        wallet = wallet_summary(self.root)
        self.assertEqual((wallet["available"], wallet["pending"]), (10_000, 0))
        payment = Commission.objects.get(kind=CommissionKind.PAIR)
        self.assertEqual((payment.beneficiary_id, payment.pair_settlement.pairs), (self.root.pk, 1))
        self.assertEqual(reconcile(), [])

    def test_running_the_settlement_again_pays_nothing_more(self):
        self.tree()
        activate_now(self.left, self.right)
        pay_week()
        self.assertEqual(pay_week(), 0)
        self.assertEqual(pay_week(), 0)
        self.assertEqual(PairSettlement.objects.count(), 1)
        self.assertEqual(wallet_summary(self.root)["available"], 10_000)

    def test_a_member_who_does_not_qualify_yet_is_paid_later_for_the_pairs_that_waited(self):
        self.tree()
        activate_now(self.ll, self.lr)  # a pair under the left child, who is not activated
        self.assertEqual(self.pairs_of(self.left), 1)
        pay_week()
        self.assertEqual(wallet_summary(self.left)["available"], 0)
        activate_now(self.left)
        pay_week(next_monday(timezone.localdate()) + timedelta(days=7))
        self.assertEqual(wallet_summary(self.left)["available"], 10_000)

    def test_a_purchase_that_activates_counts_in_the_rows_and_completes_the_pair(self):
        self.tree()
        item = f.product("1000.00")
        activate_now(self.left)
        f.paid_order(self.right, item)
        self.assertEqual(self.pairs_of(self.root), 1)
        self.assertEqual(PairCompletion.objects.get().trigger_member_id, self.right.pk)

    def test_pairs_stay_when_the_activating_order_is_refunded_or_cancelled(self):
        self.tree()
        item = f.product("1000.00")
        activate_now(self.left)
        order = f.paid_order(self.right, item)
        self.assertEqual(pay_week(), 1)
        refund(order, 100_000, "full", self.admin)
        self.assertEqual(PairCompletion.objects.get().status, PairStatus.SETTLED)
        self.assertEqual(wallet_summary(self.root)["available"], 10_000)
        self.assertEqual(pairs.verify(), [])
        self.assertEqual(reconcile(), [])

    def test_an_unpaid_pair_stays_payable_when_the_activating_order_is_cancelled(self):
        self.tree()
        activate_now(self.left)
        order = f.paid_order(self.right, f.product("1000.00"))
        transition_order_status(order=order, new_status="cancelled", force=True)
        f.drain()
        self.assertEqual(PairCompletion.objects.get().status, PairStatus.OPEN)
        self.assertEqual(pay_week(), 1)
        self.assertEqual(wallet_summary(self.root)["available"], 10_000)

    def test_moving_unpaid_people_recounts_the_rows(self):
        self.tree()
        activate_now(self.left, self.right)
        self.assertEqual(self.pairs_of(self.root), 1)
        spare = place(self.root, self.ll, "L")
        network.move_subtree(self.right, spare, "L", actor=self.admin, reason="Entry error")
        f.drain()
        self.assertEqual(self.pairs_of(self.root), 0)
        self.assertEqual(self.counters(self.root), {1: (1, 0), 4: (1, 0)})
        self.assertFalse(PairCompletion.objects.filter(member=self.root, status=PairStatus.OPEN).exists())
        self.assertEqual(pairs.verify(), [])

    def test_a_branch_counted_in_a_paid_row_cannot_be_moved(self):
        self.tree()
        activate_now(self.left, self.right)
        pay_week()
        spare = place(self.root, self.ll, "L")
        with self.assertRaisesMessage(BusinessError, "already been paid"):
            network.move_subtree(self.right, spare, "L", actor=self.admin, reason="Entry error")

    def test_the_counters_agree_with_the_tree(self):
        self.tree()
        activate_now(self.left, self.ll, self.rr, self.rl)
        self.assertEqual(pairs.verify(), [])
        PairCounter.objects.filter(member=self.root, row=1).update(left=5)
        self.assertIn("Pair counter of member", " ".join(pairs.verify()))

    def test_the_backfill_counts_members_activated_before_pairs_existed(self):
        self.tree()
        activate_now(self.left, self.right, self.ll)
        expected = {(c.member_id, c.row): (c.left, c.right) for c in PairCounter.objects.all()}
        PairCounter.objects.all().delete()
        PairCredit.objects.all().delete()
        PairCompletion.objects.all().delete()
        from django.apps import apps

        importlib.import_module("compensation.migrations.0006_count_activated_members").count_activated(apps, None)
        actual = {(c.member_id, c.row): (c.left, c.right) for c in PairCounter.objects.all()}
        self.assertEqual(actual, expected)
        self.assertEqual(pairs.verify(), [])
        self.assertFalse(PairCompletion.objects.exists())  # nothing from before is ever paid

    def test_a_move_after_the_backfill_does_not_make_the_old_pairs_payable(self):
        self.tree()
        activate_now(self.left, self.right, self.ll)
        PairCounter.objects.all().delete()
        PairCredit.objects.all().delete()
        PairCompletion.objects.all().delete()
        from django.apps import apps

        importlib.import_module("compensation.migrations.0006_count_activated_members").count_activated(apps, None)
        self.assertEqual(self.pairs_of(self.root), 1)  # the pair from before pairs were paid
        network.move_subtree(self.ll, self.lr, "L", actor=self.admin, reason="Entry error")
        f.drain()
        self.assertEqual(self.pairs_of(self.root), 1)
        self.assertFalse(PairCompletion.objects.exists())
        self.assertEqual(pay_week(), 0)
        self.assertEqual(pairs.verify(), [])

    def test_a_member_activated_before_being_placed_is_counted_once_placed(self):
        self.tree()
        activate_now(self.left)
        PairCredit.objects.filter(member=self.left).delete()
        PairCounter.objects.all().delete()
        from compensation.handlers import on_member_placed

        on_member_placed({"member_id": self.left.pk})
        self.assertEqual(self.counters(self.root), {1: (1, 0)})
        self.assertEqual(pairs.verify(), [])

    def test_the_monday_task_pays_through_celery_entry_point(self):
        from compensation.tasks import run_pair_settlement

        self.tree()
        activate_now(self.left, self.right)
        # The pair formed this week is paid from next Monday, so today's run owes nothing and must not fail.
        self.assertEqual(run_pair_settlement(), 0)
        self.assertEqual(PairSettlement.objects.count(), 0)


class PairCapTests(PairFixture, TestCase):
    plan_overrides = {"pair_weekly_cap": 2}

    def test_pairs_over_the_weekly_cap_carry_to_the_next_monday(self):
        tree = PairTests.tree
        tree(self)
        activate_now(self.left, self.right, self.ll, self.lr, self.rl, self.rr)
        self.assertEqual(pair_summary(self.root)["pairs"], 3)
        first_monday = next_monday(timezone.localdate())
        pay_week(first_monday)
        self.assertEqual(wallet_summary(self.root)["available"], 20_000)
        pay_week(first_monday)
        self.assertEqual(wallet_summary(self.root)["available"], 20_000)
        pay_week(first_monday + timedelta(days=7))
        self.assertEqual(wallet_summary(self.root)["available"], 30_000)
        own = PairSettlement.objects.filter(member=self.root).order_by("id")
        self.assertEqual(list(own.values_list("pairs", flat=True)), [2, 1])
        self.assertEqual(reconcile(), [])


class PairsNotPaidYetTests(PairFixture, TestCase):
    plan_overrides = {"pair_enabled": False, "joining_enabled": True}  # a plan must pay something

    def test_pairs_formed_while_no_plan_paid_them_are_never_paid(self):
        PairTests.tree(self)
        activate_now(self.left, self.right)
        self.assertEqual(pair_summary(self.root)["pairs"], 1)  # still counted
        self.assertEqual(PairCompletion.objects.get().status, PairStatus.NOT_PAID)
        f.active_plan(self.admin, **INCOME)  # a plan that pays pairs comes into force afterwards
        self.assertEqual(pay_week(), 0)
        self.assertEqual(PairSettlement.objects.count(), 0)


class RowCountingMathTests(TestCase):
    def test_counts_by_ancestor_and_row(self):
        owners = {"": 1, "L": 2, "R": 3, "LL": 4, "RR": 5}
        counts = row_counts(["L", "R", "LL", "RR"], owners)
        self.assertEqual(counts[(1, 1)], [1, 1])
        self.assertEqual(counts[(1, 2)], [1, 1])
        self.assertEqual(counts[(2, 1)], [1, 0])
        self.assertEqual(counts[(3, 1)], [0, 1])

    def test_week_helpers(self):
        monday = datetime(2026, 12, 7).date()
        self.assertEqual(week_start(monday), monday)
        self.assertEqual(week_start(monday + timedelta(days=6)), monday)
        self.assertEqual(next_monday(monday), monday + timedelta(days=7))
        self.assertEqual(next_monday(monday + timedelta(days=6)), monday + timedelta(days=7))


class RepurchaseReferralTests(TestCase):
    def setUp(self):
        self.root = f.root_member()
        self.admin = self.root.user
        self.chain = f.chain(self.root, 6)  # each sponsored by the previous one, all activated
        self.item = f.product("1000.00")
        f.active_plan(self.admin, **{**INCOME, "joining_enabled": False, "pair_enabled": False})

    def amounts(self, order):
        return {c.beneficiary_id: c.amount_paise for c in Commission.objects.filter(order=order, kind="referral")}

    def test_the_first_purchase_earns_nothing_and_later_ones_pay_five_levels_by_distance(self):
        buyer = f.register(self.chain[-1])
        first = f.paid_order(buyer, self.item)
        self.assertEqual(self.amounts(first), {})
        self.assertIn("repurchase", first.commission_run.note)
        second = f.paid_order(buyer, self.item)
        upline = [self.chain[-1], *reversed(self.chain[:-1])]
        # The buyer's sponsor is level 1 (5%), then 4, 3, 2 and 1%; nothing beyond level 5.
        self.assertEqual(self.amounts(second), {m.pk: a for m, a in zip(upline, [5000, 4000, 3000, 2000, 1000])})
        self.assertNotIn(self.chain[0].pk, self.amounts(second))

    def test_every_order_after_the_first_is_a_repurchase_whether_or_not_it_activates(self):
        buyer = f.register(self.chain[-1])
        small = f.product("500.00")
        self.assertEqual(self.amounts(f.paid_order(buyer, small)), {})  # the first purchase, too small to activate
        self.assertTrue(self.amounts(f.paid_order(buyer, small)))
        self.assertTrue(self.amounts(f.paid_order(buyer, self.item)))  # activates, and is a repurchase as well
        self.assertTrue(self.amounts(f.paid_order(buyer, small)))

    def test_repurchase_income_stays_when_the_order_is_refunded(self):
        buyer = f.register(self.chain[-1])
        f.paid_order(buyer, self.item)
        order = f.paid_order(buyer, self.item)
        refund(order, 100_000, "full", self.admin)
        commissions = Commission.objects.filter(order=order, kind="referral")
        self.assertEqual(commissions.count(), 5)
        self.assertEqual(sum(c.reversed_paise for c in commissions), 0)

    def test_a_cancelled_first_order_is_not_an_earlier_purchase(self):
        buyer = f.register(self.chain[-1])
        first = f.paid_order(buyer, self.item)
        transition_order_status(order=first, new_status="cancelled", force=True)
        f.drain()
        self.assertEqual(self.amounts(f.paid_order(buyer, self.item)), {})

    def test_the_repurchase_minimum_comes_from_the_shop_settings(self):
        from core.services import get_site_settings

        settings = get_site_settings()
        settings.repurchase_min_amount = Decimal("1500")
        settings.save(update_fields=["repurchase_min_amount"])
        buyer = f.register(self.chain[-1])
        f.paid_order(buyer, self.item)
        small = f.paid_order(buyer, self.item)  # Rs 1000 is below the Rs 1500 minimum
        self.assertEqual(self.amounts(small), {})
        self.assertIn("repurchase minimum", small.commission_run.note)
        self.assertTrue(self.amounts(f.paid_order(buyer, f.product("1500.00"))))

    def test_a_member_activated_by_staff_earns_for_the_upline_from_the_second_order(self):
        buyer = self.chain[-1]
        self.assertEqual(self.amounts(f.paid_order(buyer, self.item)), {})  # still their first purchase
        self.assertTrue(self.amounts(f.paid_order(buyer, self.item)))

    def test_earnings_wait_for_the_first_of_next_month_and_then_release(self):
        buyer = f.register(self.chain[-1])
        f.paid_order(buyer, self.item)
        order = f.paid_order(buyer, self.item)
        commission = Commission.objects.filter(order=order, kind="referral").first()
        self.assertEqual(commission.available_at, first_of_next_month(timezone.now()))
        self.assertEqual(earnings.release_due(), 0)
        self.assertEqual(wallet_summary(self.chain[-1])["available"], 0)
        self.assertGreater(earnings.release_due(now=commission.available_at), 0)
        self.assertEqual(wallet_summary(self.chain[-1])["available"], 5000)
        self.assertEqual(reconcile(), [])

    def test_a_retail_customer_referred_by_a_member_earns_no_repurchase_commission(self):
        order = f.paid_order(None, self.item, referral_code=self.chain[1].referral_code)
        self.assertEqual(self.amounts(order), {})

    def test_every_product_qualifies_by_default_and_can_be_switched_off(self):
        buyer = f.register(self.chain[-1])
        f.paid_order(buyer, self.item)
        plain = f.product("1000.00")
        ProductCompensation.objects.filter(product=plain).delete()  # no settings record at all
        self.assertEqual(sum(self.amounts(f.paid_order(buyer, plain)).values()), 15_000)
        switched_off = f.product("1000.00", eligible=False)
        self.assertEqual(self.amounts(f.paid_order(buyer, switched_off)), {})

    def test_the_product_toggle_defaults_to_on(self):
        self.assertTrue(ProductCompensation._meta.get_field("referral_eligible").default)

    def test_the_amount_is_the_price_after_discount_without_delivery(self):
        buyer = f.register(self.chain[-1])
        f.paid_order(buyer, self.item)
        order = f.paid_order(buyer, self.item, quantity=2)
        run = order.commission_run
        self.assertEqual(run.commissionable_paise, 200_000)  # two at Rs 1,000; delivery never counts
        self.assertEqual(self.amounts(order)[self.chain[-1].pk], 10_000)

    def test_the_summary_shows_what_is_held_and_when(self):
        buyer = f.register(self.chain[-1])
        f.paid_order(buyer, self.item)
        f.paid_order(buyer, self.item)
        summary = repurchase_summary(self.chain[-1])
        self.assertEqual((summary["earned_paise"], summary["held_paise"]), (5000, 5000))
        self.assertEqual(summary["next_payout"], first_of_next_month(timezone.now()))


class SettlementDateTests(TestCase):
    def aware(self, *args):
        return timezone.make_aware(datetime(*args))

    def test_first_of_next_month(self):
        self.assertEqual(first_of_next_month(self.aware(2026, 12, 3, 10)), self.aware(2027, 1, 1))
        self.assertEqual(first_of_next_month(self.aware(2026, 2, 28, 23, 59)), self.aware(2026, 3, 1))
        self.assertEqual(first_of_next_month(self.aware(2026, 3, 1, 0, 0)), self.aware(2026, 4, 1))

    def test_monthly_pays_on_the_first_of_the_next_month_whatever_the_holding_days(self):
        version = PlanVersion(referral_settlement="monthly", commission_holding_days=7)
        self.assertEqual(referral_available_at(version, self.aware(2026, 12, 3)), self.aware(2027, 1, 1))
        self.assertEqual(referral_available_at(version, self.aware(2026, 12, 28)), self.aware(2027, 1, 1))
        self.assertEqual(referral_available_at(version, self.aware(2026, 12, 31, 23, 59)), self.aware(2027, 1, 1))

    def test_holding_mode_uses_the_holding_days(self):
        version = PlanVersion(referral_settlement="holding", commission_holding_days=3)
        now = self.aware(2026, 12, 3)
        self.assertEqual(referral_available_at(version, now), now + timedelta(days=3))


class PlanSettingsTests(TestCase):
    def setUp(self):
        self.admin = f.superuser()

    def draft(self, **settings):
        version = plans.create_plan(code=f"p{f.number()}", name="Plan", actor=self.admin)
        return plans.update_settings(version, settings, actor=self.admin)

    def test_amounts_are_required_for_the_new_incomes(self):
        problems = " ".join(plans.validation_problems(self.draft(joining_enabled=True, pair_enabled=True)))
        self.assertIn("joining bonus amount", problems)
        self.assertIn("each pair", problems)

    def test_a_plan_can_pay_only_joining_or_only_pairs(self):
        self.assertEqual(plans.validation_problems(self.draft(pair_enabled=True, pair_rate_paise=10_000)), [])
        self.assertEqual(plans.validation_problems(self.draft(joining_enabled=True, joining_bonus_paise=10_000)), [])

    def test_a_copy_keeps_the_new_settings_and_the_terms_lock_when_approved(self):
        version = f.active_plan(self.admin, **INCOME)
        copy = plans.new_version(version, actor=self.admin)
        self.assertEqual(
            (copy.joining_bonus_paise, copy.pair_rate_paise, copy.pair_weekly_cap, copy.referral_repurchase_only),
            (10_000, 10_000, 50, True),
        )
        with self.assertRaises(BusinessError):
            plans.update_settings(version, {"pair_rate_paise": 20_000}, actor=self.admin)

    def test_a_site_unlocked_for_testing_lets_an_active_plan_be_edited_in_place(self):
        version = f.active_plan(self.admin, **INCOME)
        with override_settings(COMPENSATION_UNLOCKED_FOR_TESTING=True):
            edited = plans.update_settings(version, {"pair_rate_paise": 20_000, "pair_weekly_cap": 80}, actor=self.admin)
            self.assertEqual((edited.pair_rate_paise, edited.pair_weekly_cap, edited.status), (20_000, 80, "active"))
            self.assertTrue(edited.is_editable)
        with self.assertRaises(BusinessError):
            plans.update_settings(edited, {"pair_rate_paise": 30_000}, actor=self.admin)

    def test_production_refuses_to_start_unlocked(self):
        import os
        import subprocess
        import sys

        env = {
            **os.environ,
            "DJANGO_SETTINGS_MODULE": "config.settings.prod",
            "DATABASE_URL": "postgres://u:p@127.0.0.1:5432/x",
            "COMPENSATION_UNLOCKED_FOR_TESTING": "True",
        }
        done = subprocess.run(
            [sys.executable, "-c", "import django; django.setup()"], env=env, capture_output=True, text=True
        )
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("COMPENSATION_UNLOCKED_FOR_TESTING must be off in production", done.stderr)

    def test_the_income_plan_command_creates_a_draft_with_the_agreed_numbers(self):
        from django.core.management import call_command

        call_command("create_income_plan", self.admin.username)
        version = PlanVersion.objects.get(plan__code="income-plan")
        self.assertEqual(version.status, "draft")
        self.assertEqual(plans.validation_problems(version), [])
        self.assertEqual(
            list(version.referral_rules.values_list("level", "rate_bps")), [(1, 500), (2, 400), (3, 300), (4, 200), (5, 100)]
        )
        self.assertEqual((version.joining_bonus_paise, version.pair_rate_paise, version.pair_weekly_cap), (10_000, 10_000, 50))
        self.assertEqual(version.referral_settlement, "monthly")
        with self.assertRaises(Exception):
            call_command("create_income_plan", self.admin.username)


class MemberPagesTests(TestCase):
    def setUp(self):
        self.root = f.root_member()
        self.admin = self.root.user
        f.active_plan(self.admin, **INCOME)
        self.sponsor = f.register(self.root)
        activate_now(self.sponsor)  # by a purchase, so the sponsor also stands in the root's left row
        self.item = f.product("1000.00")

    def get(self, member, name, **query):
        self.client.force_login(member.user)
        return self.client.get(reverse(name), query)

    def test_an_inactive_member_is_told_what_to_buy(self):
        member = f.register(self.sponsor)
        response = self.get(member, "portal:home")
        self.assertContains(response, "not active yet")
        self.assertContains(response, "1000")
        f.paid_order(member, self.item)
        self.assertNotContains(self.get(member, "portal:home"), "not active yet")

    def test_the_profile_shows_purchases_and_earnings(self):
        member = f.register(self.sponsor)
        f.paid_order(member, self.item)
        f.paid_order(member, self.item)
        response = self.get(self.sponsor, "portal:profile")
        self.assertContains(response, "Joining bonus")
        self.assertContains(response, "Repurchase referral")
        self.assertContains(self.get(member, "portal:profile"), "Orders paid")
        summary = purchase_summary(member)
        self.assertEqual(summary["count"], 2)
        self.assertEqual(summary["spent"], Decimal("2000.00"))

    def test_cancelled_orders_are_not_counted_as_purchases(self):
        member = f.register(self.sponsor)
        keep = f.paid_order(member, self.item)
        gone = f.paid_order(member, self.item)
        transition_order_status(order=gone, new_status="cancelled", force=True)
        f.drain()
        summary = purchase_summary(member)
        self.assertEqual((summary["count"], summary["spent"]), (1, keep.total_amount))

    def test_the_profile_shows_team_levels_history_and_transactions(self):
        member = f.register(self.sponsor)
        order = f.paid_order(member, self.item)
        f.paid_order(member, self.item)
        page = self.get(self.sponsor, "portal:profile")
        for text in ("Binary team", "Commission status", "Referral levels and repurchase commission", "Level 1", "Purchase history", "Wallet transactions"):
            self.assertContains(page, text)
        self.assertContains(self.get(member, "portal:profile"), order.order_number)
        self.assertContains(page, "Joining bonus")  # the sponsor's wallet statement
        self.client.force_login(self.admin)
        detail = self.client.get(reverse("dashboard:member-detail", args=[self.sponsor.pk]))
        self.assertContains(detail, "Referral levels and repurchase commission")
        self.assertContains(detail, "Wallet transactions")

    def test_the_pairs_page_lists_rows(self):
        activate_now(place(self.root, self.root, "R"))  # the sponsor, activated in setUp, stands on the left
        response = self.get(self.root, "portal:pairs")
        self.assertContains(response, "Row by row")
        self.assertContains(response, "Waiting for Monday")
        self.assertEqual(pair_summary(self.root)["rows"], [{"row": 1, "left": 1, "right": 1, "pairs": 1, "alone": 0, "alone_side": ""}])

    def test_the_referral_page_and_the_earnings_filters_work_for_the_new_kinds(self):
        member = f.register(self.sponsor)
        f.paid_order(member, self.item)
        f.paid_order(member, self.item)
        self.assertContains(self.get(self.sponsor, "portal:referrals"), "Joining bonus")
        self.assertContains(self.get(self.sponsor, "portal:earnings", kind="joining"), "was activated")
        self.assertEqual(self.get(self.sponsor, "portal:earnings", kind="pair").status_code, 200)
        self.assertEqual(self.get(self.sponsor, "portal:earnings-export").status_code, 200)

    def test_the_admin_member_page_shows_the_income_summary(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse("dashboard:member-detail", args=[self.sponsor.pk]))
        self.assertContains(response, "Purchases and income")
        self.assertContains(response, "Pair rows")
        self.assertEqual(self.client.get(reverse("dashboard:commissions")).status_code, 200)
        self.assertEqual(self.client.get(reverse("dashboard:product-compensation")).status_code, 200)

    def test_the_admin_earnings_screen_lists_pair_payments_and_can_run_the_job(self):
        activate_now(place(self.root, self.root, "R"))
        self.client.force_login(self.admin)
        self.assertEqual(pay_week(), 1)
        page = self.client.get(reverse("dashboard:commissions"))
        self.assertContains(page, "Recent pair payments")
        self.assertContains(page, "Pair income")
        response = self.client.post(reverse("dashboard:compensation-process"), {"job": "pairs"}, follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(PairSettlement.objects.filter(member=self.root).count(), 1)

    def test_every_compensation_table_is_in_the_django_admin_and_money_is_read_only(self):
        from django.contrib import admin

        self.client.force_login(self.admin)
        models = [model for model in admin.site._registry if model._meta.app_label == "compensation"]
        self.assertGreaterEqual(len(models), 20)
        for model in models:
            with self.subTest(model=model.__name__):
                self.assertEqual(self.client.get(f"/admin/compensation/{model._meta.model_name}/").status_code, 200)
        activated = PlanVersion.objects.get(status="active")
        page = self.client.get(f"/admin/compensation/planversion/{activated.pk}/change/")
        self.assertNotContains(page, 'name="_save"')  # an active plan is never edited in place
        f.paid_order(f.register(self.sponsor), self.item)
        commission = Commission.objects.filter(kind=CommissionKind.JOINING).first()
        self.assertNotContains(self.client.get(f"/admin/compensation/commission/{commission.pk}/change/"), 'name="_save"')

    def test_the_admin_member_page_has_an_edit_button_that_leads_to_the_edit_form(self):
        self.client.force_login(self.admin)
        page = self.client.get(reverse("dashboard:member-detail", args=[self.sponsor.pk]))
        self.assertContains(page, f'href="/dashboard/members/{self.sponsor.pk}/#actions"')
        self.assertContains(page, 'id="actions"')
        self.assertContains(page, "Edit profile")

    def test_the_settings_page_has_the_activation_minimum(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse("dashboard:settings"))
        self.assertContains(response, "Minimum purchase to activate a member")

    def test_the_api_lists_the_new_kinds(self):
        member = f.register(self.sponsor)
        f.paid_order(member, self.item)
        self.client.force_login(self.sponsor.user)
        response = self.client.get("/api/v1/compensation/commissions/", {"kind": "joining"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["results"][0]["kind"], "joining")

    def test_the_summary_for_a_member_with_nothing_is_empty_not_broken(self):
        newcomer = f.register(self.sponsor)
        summary = pair_summary(newcomer)
        self.assertEqual((summary["pairs"], summary["rows"]), (0, []))
        self.assertEqual(joining_summary(newcomer), {"count": 0, "earned_paise": 0})
        self.assertEqual(repurchase_summary(newcomer)["earned_paise"], 0)
