from datetime import date, timedelta

from django.db import DatabaseError, IntegrityError, transaction
from django.db.models import Sum
from django.test import TestCase, override_settings
from django.utils import timezone

from compensation.models import (
    BinaryAccount,
    BinaryMatch,
    BinaryVolumeEntry,
    Commission,
    CommissionRun,
    PlanStatus,
    PlanVersion,
    ReferralRule,
    RowEntitlement,
    RowEvent,
    RowProgress,
)
from compensation.services import binary, earnings, orders, plans
from core.exceptions import BusinessError
from ledger.selectors import reconcile, wallet_summary
from members.services import activate, set_status
from network import services as network
from orders.services import transition_order_status
from payments import refunds
from tests_platform import factories as f
from tokens.selectors import summary as token_summary

RATES = [500, 400, 300, 200, 100]


def volume_is_consistent(test):
    for account in BinaryAccount.objects.all():
        for side, stored in (("L", account.left_paise), ("R", account.right_paise)):
            total = BinaryVolumeEntry.objects.filter(member=account.member, side=side).aggregate(
                s=Sum("amount_paise"))["s"] or 0
            test.assertEqual(total, stored, f"member {account.member_id} {side}")


class PlanGovernanceTests(TestCase):
    def setUp(self):
        self.admin = f.superuser()

    def draft(self, **settings):
        version = plans.create_plan(code=f"p{f.number()}", name="Plan", actor=self.admin)
        plans.update_settings(version, settings, actor=self.admin)
        return version

    def test_activation_requires_legal_approval(self):
        version = self.draft(referral_enabled=True, referral_max_total_bps=500)
        plans.replace_rules(version, referral=[{"level": 1, "rate_bps": 500}], actor=self.admin)
        plans.transition(version, PlanStatus.PENDING_APPROVAL, actor=self.admin)
        plans.transition(version, PlanStatus.APPROVED, actor=self.admin)
        with self.assertRaisesMessage(BusinessError, "legal approval"):
            plans.transition(version, PlanStatus.ACTIVE, actor=self.admin)
        with self.assertRaises(IntegrityError), transaction.atomic():
            PlanVersion.objects.filter(pk=version.pk).update(status="active")

    def test_a_draft_cannot_jump_to_active(self):
        with self.assertRaises(BusinessError):
            plans.transition(self.draft(), PlanStatus.ACTIVE, actor=self.admin, legal_reference="x")

    def test_rates_above_the_ceiling_and_signup_rewards_are_rejected(self):
        version = self.draft(referral_enabled=True, referral_max_total_bps=800, rows_enabled=True)
        plans.replace_rules(
            version,
            referral=[{"level": 1, "rate_bps": 500}, {"level": 2, "rate_bps": 400}],
            rows=[{"row_number": 1, "criterion": "occupied", "reward_type": "cash", "reward_amount": 100}],
            actor=self.admin,
        )
        version.refresh_from_db()
        problems = " ".join(plans.validation_problems(version))
        self.assertIn("above the 8% ceiling", problems)
        self.assertIn("mere sign-ups", problems)

    def test_approved_terms_are_locked_by_the_database(self):
        version = f.active_plan(self.admin, referral=RATES)
        with self.assertRaises(BusinessError):
            plans.update_settings(version, {"commission_holding_days": 1}, actor=self.admin)
        for tamper in (
            lambda: ReferralRule.objects.filter(version=version, level=1).update(rate_bps=9000),
            lambda: ReferralRule.objects.filter(version=version).delete(),
            lambda: ReferralRule.objects.create(version=version, level=6, rate_bps=1),
            lambda: PlanVersion.objects.filter(pk=version.pk).update(referral_max_total_bps=9000),
        ):
            with self.assertRaises(DatabaseError), transaction.atomic():
                tamper()

    def test_new_version_copies_rules_and_activation_retires_the_old_one(self):
        first = f.active_plan(self.admin, referral=RATES)
        second = plans.new_version(first, actor=self.admin)
        self.assertEqual((second.number, second.status, second.referral_rules.count()), (2, "draft", 5))
        self.assertEqual(second.legal_approval_reference, "")
        for state in (PlanStatus.PENDING_APPROVAL, PlanStatus.APPROVED):
            plans.transition(second, state, actor=self.admin)
        plans.transition(second, PlanStatus.ACTIVE, actor=self.admin, legal_reference="LEGAL-2")
        first.refresh_from_db()
        self.assertEqual(first.status, "retired")

    @override_settings(COMPENSATION_REQUIRE_SECOND_APPROVER=True)
    def test_second_approver_policy(self):
        version = self.draft(binary_enabled=True, binary_rate_bps=1000)
        plans.transition(version, PlanStatus.PENDING_APPROVAL, actor=self.admin)
        with self.assertRaises(BusinessError):
            plans.transition(version, PlanStatus.APPROVED, actor=self.admin)
        plans.transition(version, PlanStatus.APPROVED, actor=f.superuser())


class ReferralTests(TestCase):
    def setUp(self):
        self.root = f.root_member()
        self.admin = self.root.user
        self.chain = f.chain(self.root, 6)
        self.buyer = self.chain[-1]
        self.item = f.product("1000.00")

    def amounts(self, order):
        return {c.beneficiary_id: c.amount_paise for c in Commission.objects.filter(order=order)}

    def test_five_levels_follow_the_sponsor_tree(self):
        f.active_plan(self.admin, referral=RATES)
        order = f.paid_order(self.buyer, self.item)
        upline = list(reversed(self.chain[:-1]))
        self.assertEqual(self.amounts(order), {m.pk: a for m, a in zip(upline, [5000, 4000, 3000, 2000, 1000])})
        self.assertEqual(wallet_summary(upline[0])["pending"], 5000)
        self.assertEqual(wallet_summary(upline[0])["available"], 0)
        self.assertEqual(reconcile(), [])

    def test_processing_an_order_again_changes_nothing(self):
        f.active_plan(self.admin, referral=RATES)
        order = f.paid_order(self.buyer, self.item)
        for _ in range(3):
            orders.process_paid_order(order.pk)
        self.assertEqual(Commission.objects.filter(order=order).count(), 5)
        self.assertEqual(CommissionRun.objects.filter(order=order).count(), 1)

    def test_unqualified_sponsor_is_skipped_and_recorded(self):
        f.active_plan(self.admin, referral=RATES)
        set_status(self.chain[4], "suspended", reason="review", actor=self.admin)
        order = f.paid_order(self.buyer, self.item)
        self.assertNotIn(self.chain[4].pk, self.amounts(order))
        self.assertEqual(self.amounts(order)[self.chain[3].pk], 4000)
        self.assertIn("good standing", str(order.commission_run.skipped))

    def test_compression_moves_levels_up(self):
        f.active_plan(self.admin, referral=RATES, referral_unqualified_rule="compress")
        set_status(self.chain[4], "suspended", reason="review", actor=self.admin)
        order = f.paid_order(self.buyer, self.item)
        self.assertEqual(self.amounts(order)[self.chain[3].pk], 5000)
        # root is the sixth sponsor up, so compression pulls it into level 5.
        self.assertEqual(self.amounts(order)[self.root.pk], 1000)

    def test_retail_customer_credits_the_referrer_and_never_joins(self):
        from members.models import Member

        f.active_plan(self.admin, referral=RATES)
        referrer = self.chain[1]
        before = Member.objects.count()
        order = f.paid_order(None, self.item, referral_code=referrer.referral_code)
        self.assertEqual(self.amounts(order)[referrer.pk], 5000)
        self.assertEqual(Member.objects.count(), before)

    def test_unreferred_retail_sale_and_ineligible_product_earn_nothing(self):
        f.active_plan(self.admin, referral=RATES)
        self.assertFalse(f.paid_order(None, self.item).commissions.exists())
        self.assertFalse(f.paid_order(self.buyer, f.product(eligible=False)).commissions.exists())

    def test_nothing_without_an_active_plan_even_if_one_appears_later(self):
        order = f.paid_order(self.buyer, self.item)
        f.active_plan(self.admin, referral=RATES)
        orders.process_paid_order(order.pk)
        self.assertFalse(Commission.objects.exists())
        self.assertIn("No compensation plan", order.commission_run.note)

    def test_payment_not_confirmed_earns_nothing(self):
        f.active_plan(self.admin, referral=RATES)
        order, _ = f.pending_order(self.buyer, self.item)
        f.drain()
        self.assertIsNone(orders.process_paid_order(order.pk))

    def test_release_after_holding_period(self):
        f.active_plan(self.admin, referral=RATES, commission_holding_days=7)
        f.paid_order(self.buyer, self.item)
        self.assertEqual(earnings.release_due(), 0)
        from datetime import timedelta
        from django.utils import timezone

        self.assertEqual(earnings.release_due(now=timezone.now() + timedelta(days=8)), 5)
        self.assertEqual(earnings.release_due(now=timezone.now() + timedelta(days=8)), 0)
        self.assertEqual(wallet_summary(self.chain[4])["available"], 5000)

    def refund(self, order, paise, key):
        refunds.request_refund(
            order, amount_paise=paise, reason="Returned", key=key, method="manual",
            manual_reference="UTR998877", actor=self.admin,
        )
        f.drain()

    def test_partial_refunds_reverse_proportionally_and_exactly(self):
        f.active_plan(self.admin, referral=RATES)
        order = f.paid_order(self.buyer, self.item, quantity=1)
        earnings.release_due()
        nearest = self.chain[4]
        self.refund(order, 33_333, "a")
        self.assertEqual(wallet_summary(nearest)["available"], 5000 - 1666)
        self.refund(order, 66_667, "b")
        for commission in Commission.objects.filter(order=order):
            self.assertEqual(commission.reversed_paise, commission.amount_paise)
            self.assertEqual(commission.status, "reversed")
        self.assertEqual(wallet_summary(nearest)["available"], 0)
        orders.process_reversal(order.pk, "refund:replayed")
        self.assertEqual(reconcile(), [])
        order.refresh_from_db()
        self.assertEqual((order.payment_state, order.order_status), ("refunded", "refunded"))

    def test_refund_cannot_exceed_captured(self):
        order = f.paid_order(self.buyer, self.item)
        self.refund(order, 60_000, "a")
        with self.assertRaises(BusinessError):
            self.refund(order, 50_000, "b")

    def test_cancelling_a_paid_order_reverses_commission_without_deleting_it(self):
        f.active_plan(self.admin, referral=RATES)
        order = f.paid_order(self.buyer, self.item)
        transition_order_status(order=order, new_status="cancelled", force=True)
        f.drain()
        self.assertEqual(Commission.objects.filter(order=order).count(), 5)
        self.assertEqual(wallet_summary(self.chain[4])["pending"], 0)
        self.assertEqual(reconcile(), [])

    def test_automatic_activation_from_personal_volume(self):
        f.active_plan(self.admin, referral=RATES, activation_min_pv=200)
        member = f.register(self.root)
        f.paid_order(member, self.item)
        member.refresh_from_db()
        self.assertFalse(member.is_activated)
        f.paid_order(member, self.item)
        member.refresh_from_db()
        self.assertTrue(member.is_activated)


class BinaryTests(TestCase):
    def setUp(self):
        self.root = f.root_member()
        self.admin = self.root.user
        self.left = f.register(self.root, activated=True, preference="left")
        self.right = f.register(self.root, activated=True, preference="right")
        self.item = f.product("1000.00")

    def plan(self, **extra):
        return f.active_plan(self.admin, binary_enabled=True, binary_rate_bps=1000, **extra)

    def account(self):
        account = BinaryAccount.objects.get(member=self.root)
        return account.left_paise, account.right_paise

    def test_volume_goes_to_the_correct_leg_once(self):
        self.plan()
        order = f.paid_order(self.left, self.item, quantity=3)
        self.assertEqual(self.account(), (300_000, 0))
        binary.credit_volume(order, self.left, 300_000)
        self.assertEqual(self.account(), (300_000, 0))
        volume_is_consistent(self)

    def test_weak_leg_matching_with_carry_forward_once_per_cycle(self):
        self.plan()
        f.paid_order(self.left, self.item, quantity=3)
        f.paid_order(self.right, self.item)
        day = date(2026, 11, 30)
        self.assertEqual(binary.run_matching(day), 1)
        self.assertEqual(binary.run_matching(day), 0)
        match = BinaryMatch.objects.get()
        self.assertEqual((match.matched_paise, match.commission_paise), (100_000, 10_000))
        self.assertEqual(self.account(), (200_000, 0))
        self.assertEqual(wallet_summary(self.root)["pending"], 10_000)
        volume_is_consistent(self)

    def test_cap_keeps_excess_volume(self):
        self.plan(binary_cap_paise=4_000)
        f.paid_order(self.left, self.item)
        f.paid_order(self.right, self.item)
        binary.run_matching()
        self.assertEqual(BinaryMatch.objects.get().commission_paise, 4_000)
        self.assertEqual(self.account(), (60_000, 60_000))

    def test_cap_can_flush_volume_and_no_carry_forward_flushes_remainder(self):
        self.plan(binary_cap_paise=4_000, binary_cap_flushes_volume=True, binary_carry_forward=False)
        f.paid_order(self.left, self.item, quantity=2)
        f.paid_order(self.right, self.item)
        binary.run_matching()
        self.assertEqual(self.account(), (0, 0))
        volume_is_consistent(self)

    def test_ineligible_member_is_not_matched(self):
        self.plan()  # requires a personally sponsored activated member on each leg
        set_status(self.right, "suspended", reason="x", actor=self.admin)
        deep = f.register(self.left, activated=True)
        f.paid_order(deep, self.item)
        self.assertEqual(binary.run_matching(), 0)

    def test_refund_after_matching_claws_back_and_restores_the_other_leg(self):
        self.plan()
        left_order = f.paid_order(self.left, self.item)
        f.paid_order(self.right, self.item)
        binary.run_matching()
        for key, paise, remaining_commission, right_free in (("a", 40_000, 6_000, 40_000), ("b", 60_000, 0, 100_000)):
            refunds.request_refund(
                left_order, amount_paise=paise, reason="Returned", key=key, method="manual",
                manual_reference="UTR1111", actor=self.admin,
            )
            f.drain()
            commission = Commission.objects.get(kind="binary")
            self.assertEqual(commission.amount_paise - commission.reversed_paise, remaining_commission)
            self.assertEqual(self.account(), (0, right_free))
            volume_is_consistent(self)
        self.assertEqual(reconcile(), [])

    def test_volume_booked_blocks_placement_moves(self):
        self.plan()
        f.paid_order(self.left, self.item)
        with self.assertRaisesMessage(BusinessError, "cannot be moved"):
            network.move_subtree(self.left, self.right, "L", actor=self.admin, reason="fix")

    def test_volume_history_is_permanent(self):
        self.plan()
        f.paid_order(self.left, self.item)
        with self.assertRaises(DatabaseError), transaction.atomic():
            BinaryVolumeEntry.objects.all().delete()


class RowTests(TestCase):
    def setUp(self):
        self.root = f.root_member()
        self.admin = self.root.user

    def plan(self, reward_type="cash", amount=25_000, **extra):
        return f.active_plan(
            self.admin,
            rows=[
                {"row_number": 1, "criterion": "activated", "reward_type": reward_type, "reward_amount": amount},
                {"row_number": 2, "criterion": "activated", "reward_type": "cash", "reward_amount": 60_000},
            ],
            **extra,
        )

    def add(self, **kwargs):
        member = f.register(self.root, **kwargs)
        f.drain()
        return member

    def progress(self, row=1):
        return RowProgress.objects.get(member=self.root, row_number=row)

    def test_row_one_needs_both_positions_qualified(self):
        self.plan()
        self.add(activated=True)
        second = self.add()
        self.assertEqual((self.progress().occupied, self.progress().qualified), (2, 1))
        self.assertFalse(RowEntitlement.objects.exists())
        activate(second, reason="ok")
        f.drain()
        self.assertIsNotNone(self.progress().completed_at)
        self.assertEqual(wallet_summary(self.root)["pending"], 25_000)

    def test_row_two_needs_four_positions_at_that_depth(self):
        self.plan()
        for _ in range(5):
            self.add(activated=True)
        self.assertEqual(self.progress(2).qualified, 3)
        self.assertIsNone(self.progress(2).completed_at)
        self.add(activated=True)
        self.assertEqual(self.progress(2).required, 4)
        self.assertIsNotNone(self.progress(2).completed_at)

    def test_reward_is_granted_once_even_across_plan_versions(self):
        first = self.plan()
        members = [self.add(activated=True), self.add(activated=True)]
        from compensation.services.rows import evaluate_member

        evaluate_member(self.root)
        second = plans.new_version(first, actor=self.admin)
        for state in (PlanStatus.PENDING_APPROVAL, PlanStatus.APPROVED):
            plans.transition(second, state, actor=self.admin)
        plans.transition(second, PlanStatus.ACTIVE, actor=self.admin, legal_reference="L2")
        evaluate_member(self.root)
        self.assertEqual(RowEntitlement.objects.filter(member=self.root, row_number=1).count(), 1)
        self.assertEqual(wallet_summary(self.root)["pending"], 25_000)
        self.assertTrue(members)

    def test_moving_someone_away_rechecks_the_old_upline(self):
        self.plan()
        leader = self.add(activated=True, preference="left")
        other = self.add(activated=True, preference="right")
        spare = f.register(other, activated=True, preference="left")
        first = f.register(leader, activated=True, preference="left")
        second = f.register(leader, activated=True, preference="right")
        f.drain()
        completed = RowProgress.objects.get(member=leader, row_number=1)
        self.assertIsNotNone(completed.completed_at)
        self.assertEqual(wallet_summary(leader)["pending"], 25_000)

        network.move_subtree(second, spare, "L", actor=self.admin, reason="Entry error")
        f.drain()
        completed.refresh_from_db()
        self.assertEqual((completed.qualified, completed.completed_at), (1, None))
        self.assertEqual(wallet_summary(leader)["pending"], 0)
        self.assertEqual(reconcile(), [])
        self.assertTrue(first)

    def test_a_replacement_version_cannot_leave_a_gap(self):
        current = self.plan()
        following = plans.new_version(current, actor=self.admin)
        for state in (PlanStatus.PENDING_APPROVAL, PlanStatus.APPROVED):
            plans.transition(following, state, actor=self.admin)
        with self.assertRaisesMessage(BusinessError, "Activate this one at the time"):
            plans.transition(
                following, PlanStatus.ACTIVE, actor=self.admin, legal_reference="L2",
                effective_from=timezone.now() + timedelta(days=2),
            )
        current.refresh_from_db()
        self.assertEqual(current.status, PlanStatus.ACTIVE)

    def test_row_rules_typed_by_an_administrator_keep_dates_and_expiry(self):
        from dashboard.views.compensation import RulesForm, _row_line

        text = "1, activated, token, 100, activated, 0, 365, 2027-01-01, 2027-12-31\n2, activated, cash, 250.00, activated, 0"
        form = RulesForm({"rows": text, "referral": ""})
        self.assertTrue(form.is_valid(), form.errors)
        first = form.cleaned_data["rows"][0]
        self.assertEqual((first["token_expiry_days"], timezone.localtime(first["ends_at"]).date()), (365, date(2028, 1, 1)))
        version = plans.create_plan(code="dated", name="Dated", actor=self.admin)
        plans.replace_rules(version, rows=form.cleaned_data["rows"], actor=self.admin)
        self.assertEqual("\n".join(_row_line(r) for r in version.row_rules.all()), text)
        self.assertFalse(RulesForm({"rows": "1, activated, cash, 5, activated, 0, 0, 2027-02-01, 2027-01-01"}).is_valid())

    def test_loss_of_qualification_reverses_reward_and_keeps_history(self):
        self.plan()
        self.add(activated=True)
        second = self.add(activated=True)
        set_status(second, "suspended", reason="fraud review", actor=self.admin)
        f.drain()
        self.assertIsNone(self.progress().completed_at)
        self.assertEqual(wallet_summary(self.root)["pending"], 0)
        self.assertEqual(RowEntitlement.objects.get().status, "reversed")
        set_status(second, "active", reason="cleared", actor=self.admin)
        f.drain()
        self.assertEqual(wallet_summary(self.root)["pending"], 25_000)
        self.assertEqual(
            list(RowEvent.objects.filter(member=self.root, row_number=1).order_by("id").values_list("kind", flat=True)),
            ["completed", "revoked", "completed"],
        )
        self.assertEqual(reconcile(), [])

    def test_token_reward_never_becomes_cash(self):
        self.plan(reward_type="token", amount=500)
        self.add(activated=True)
        self.add(activated=True)
        self.assertEqual(token_summary(self.root)["available"], 500)
        self.assertEqual(wallet_summary(self.root)["pending"], 0)
        self.assertFalse(Commission.objects.filter(kind="row").exists())

    def test_reward_waits_until_the_beneficiary_qualifies(self):
        self.plan()
        parent = self.add(preference="left")
        for side in ("L", "R"):
            f.register(parent, activated=True, parent_code=parent.referral_code, side=side)
        f.drain()
        self.assertFalse(RowEntitlement.objects.filter(member=parent).exists())
        activate(parent, reason="now eligible")
        f.drain()
        self.assertTrue(RowEntitlement.objects.filter(member=parent, row_number=1).exists())

    def test_sales_criterion_uses_personal_volume(self):
        f.active_plan(
            self.admin,
            rows=[{"row_number": 1, "criterion": "sales", "min_pv": 100, "reward_type": "cash", "reward_amount": 1_000}],
        )
        item = f.product(pv=100)
        a, b = self.add(), self.add()
        f.paid_order(a, item)
        self.assertEqual(self.progress().qualified, 1)
        f.paid_order(b, item)
        self.assertIsNotNone(self.progress().completed_at)
