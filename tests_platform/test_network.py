from django.db import DatabaseError, IntegrityError, transaction
from django.test import TestCase
from django.urls import reverse

from core.exceptions import BusinessError
from ledger.models import LedgerAccount
from members.models import Member
from members.services import RegistrationError
from network import selectors, services
from network.models import BinaryPosition, PlacementHistory
from tests_platform import factories as f


class RegistrationTests(TestCase):
    def setUp(self):
        self.root = f.root_member()

    def test_registration_creates_every_related_record(self):
        member = f.register(self.root)
        self.assertEqual(member.sponsor_node.sponsor, self.root)
        self.assertEqual(member.position.parent, self.root)
        self.assertEqual(member.position.side, "L")
        self.assertEqual(LedgerAccount.objects.filter(member=member).count(), 4)
        self.assertEqual(member.token_account.available, 0)
        self.assertFalse(member.is_activated)
        self.assertEqual(member.placement_history.count(), 1)

    def test_the_admin_who_is_a_member_is_recorded_as_registrar(self):
        sponsor = f.register(self.root)
        self.client.force_login(self.root.user)
        self.client.post(
            reverse("dashboard:member-register"),
            {"sponsor_code": sponsor.referral_code, "full_name": "Entered By Office", "email": "office@mail.test",
             "mobile": "9811111111", "username": "officeentry", "password": f.PASSWORD, "preference": "auto",
             "accept_agreement": "on"},
        )
        member = Member.objects.get(email="office@mail.test")
        self.assertEqual((member.registered_by, member.sponsor_node.sponsor), (self.root, sponsor))

    def test_balanced_placement_fills_rows_left_to_right(self):
        paths = [f.register(self.root).position.path for _ in range(6)]
        self.assertEqual(paths, ["L", "R", "LL", "LR", "RL", "RR"])

    def test_leg_preference_and_outer_strategy(self):
        first = f.register(self.root, preference="right")
        second = f.register(self.root, preference="right")
        self.assertEqual((first.position.path, second.position.path), ("R", "RL"))
        parent_id, side = services.find_open_position(self.root, "right", "outer")
        self.assertEqual((parent_id, side), (first.pk, "R"))

    def test_sponsor_and_placement_are_independent(self):
        a = f.register(self.root)
        f.register(self.root)
        spilled = f.register(self.root)
        self.assertEqual(spilled.sponsor_node.sponsor, self.root)
        self.assertEqual(spilled.position.parent, a)
        self.assertEqual(spilled.sponsor_node.depth, 1)
        self.assertEqual(spilled.position.depth, 2)

    def test_invalid_registrations_leave_nothing_behind(self):
        existing = f.register(self.root)
        users, members = Member.objects.count(), Member.objects.count()
        for overrides in (
            {"email": existing.email.upper()},
            {"mobile": existing.mobile},
            {"sponsor_code": "NOSUCHCODE"},
            {"accept_agreement": False},
            {"password": "short"},
        ):
            with self.assertRaises(RegistrationError, msg=str(overrides)):
                f.register(self.root, **overrides)
        self.assertEqual((Member.objects.count(), Member.objects.count()), (users, members))

    def test_failed_placement_rolls_back_the_whole_registration(self):
        child = f.register(self.root)
        before = f.User.objects.count()
        with self.assertRaises(services.PlacementTaken):
            f.register(self.root, parent_code=self.root.referral_code, side=child.position.side)
        self.assertEqual(f.User.objects.count(), before)
        self.assertEqual(Member.objects.count(), 2)

    def test_manual_parent_must_be_in_the_sponsors_team(self):
        a, b = f.register(self.root), f.register(self.root)
        with self.assertRaises(RegistrationError):
            f.register(a, parent_code=b.referral_code, side="L")

    def test_database_rejects_two_children_on_one_side_and_self_parent(self):
        a, b = f.register(self.root), f.register(self.root)
        with self.assertRaises(IntegrityError), transaction.atomic():
            BinaryPosition.objects.filter(member=b).update(side=a.position.side)
        with self.assertRaises(IntegrityError), transaction.atomic():
            BinaryPosition.objects.filter(member=a).update(parent=a)

    def test_only_one_root(self):
        with self.assertRaises(BusinessError):
            from members.services import bootstrap_root

            bootstrap_root(user=f.superuser(), full_name="Second", mobile="9111111111")


class CorrectionAndVisibilityTests(TestCase):
    def setUp(self):
        self.root = f.root_member()
        self.members = [f.register(self.root) for _ in range(6)]  # L R LL LR RL RR
        self.admin = self.root.user

    def path(self, member):
        return BinaryPosition.objects.get(member=member).path

    def test_cannot_move_a_member_into_their_own_branch(self):
        left, left_left = self.members[0], self.members[2]
        with self.assertRaisesMessage(BusinessError, "own branch"):
            services.move_subtree(left, left_left, "L", actor=self.admin, reason="test")

    def test_moving_a_branch_rewrites_every_descendant(self):
        left, right_right, left_left = self.members[0], self.members[5], self.members[2]
        services.move_subtree(left, right_right, "L", actor=self.admin, reason="Entry error")
        self.assertEqual(self.path(left), "RRL")
        self.assertEqual(self.path(left_left), "RRLL")
        self.assertEqual(BinaryPosition.objects.get(member=self.root).child_count, 1)
        self.assertEqual(BinaryPosition.objects.get(member=right_right).child_count, 1)
        self.assertEqual(PlacementHistory.objects.filter(member=left, mode="correction").count(), 1)

    def test_placement_history_cannot_be_rewritten(self):
        entry = PlacementHistory.objects.filter(member=self.members[0]).first()
        with self.assertRaises(DatabaseError), transaction.atomic():
            PlacementHistory.objects.filter(pk=entry.pk).update(reason="changed")
        with self.assertRaises(DatabaseError), transaction.atomic():
            entry.delete()

    def test_members_only_see_their_own_subtree_without_personal_data(self):
        left, right = self.members[0], self.members[1]
        self.assertIsNone(selectors.binary_tree(left, right, 2))
        self.assertIsNone(selectors.binary_tree(left, self.root, 2))
        tree = selectors.binary_tree(self.root, self.root, 2)
        self.assertEqual(tree["counts"]["left"], 3)
        self.assertEqual(tree["root"]["left"]["left"]["member_id"], self.members[2].member_id)
        text = str(tree)
        for member in self.members:
            self.assertNotIn(member.email, text)
            self.assertNotIn(member.mobile, text)

    def test_tree_depth_is_bounded(self):
        self.assertEqual(selectors.binary_tree(None, self.root, 50)["depth"], selectors.MAX_TREE_DEPTH)

    def test_sponsor_levels(self):
        chain = f.chain(self.members[0], 3, activated=False)
        levels = selectors.sponsor_level_counts(self.members[0])
        self.assertEqual([row["total"] for row in levels], [1, 1, 1])
        self.assertEqual(chain[-1].sponsor_node.ancestor_ids()[0], chain[-2].pk)


class TreeViewTests(TestCase):
    """The tree reads and pages that draw it: up to seven levels in one bounded response."""

    def setUp(self):
        self.root = f.root_member()
        self.members = [f.register(self.root) for _ in range(6)]  # L R LL LR RL RR

    def test_seven_levels_are_allowed_and_report_the_real_height(self):
        tree = selectors.binary_tree(None, self.root, 7)
        self.assertEqual((tree["depth"], tree["height"]), (7, 2))
        self.assertEqual(selectors.binary_tree(None, self.members[0], 7)["height"], 1)
        self.assertEqual(selectors.binary_tree(None, self.members[5], 7)["height"], 0)

    def test_every_node_says_how_many_positions_below_it_are_open(self):
        tree = selectors.binary_tree(None, self.root, 3)
        self.assertEqual(tree["root"]["open_positions"], 0)
        self.assertEqual(tree["root"]["left"]["left"]["open_positions"], 2)
        self.assertEqual(selectors.binary_tree(None, self.members[5], 3)["root"]["open_positions"], 2)

    def test_a_deep_tree_stays_inside_one_bounded_read(self):
        f.chain(self.members[5], 8)
        with self.assertNumQueries(6):  # fixed, whatever the size of the team
            tree = selectors.binary_tree(None, self.root, 7)
        self.assertEqual(tree["height"], 10)

        def count(node):
            return 1 + sum(count(node[key]) for key in ("left", "right") if node[key])

        self.assertLessEqual(count(tree["root"]), 127)

    def test_the_member_page_loads_the_drawing_code_and_stamps_it_with_a_version(self):
        self.client.force_login(self.root.user)
        html = self.client.get(reverse("portal:tree")).content.decode()
        self.assertIn("data-tree-dialog", html)  # tapping a member opens a details pop-up
        self.assertNotIn("data-tree-focus", html)
        self.assertIn("binary-tree.js?v=", html)
        self.assertIn("7 levels", html)
        self.assertNotIn("data-zoom", html)  # nothing to zoom or scroll any more

    def test_the_admin_page_shares_the_same_drawing(self):
        self.client.force_login(self.root.user)
        html = self.client.get(reverse("dashboard:network-tree")).content.decode()
        self.assertIn("data-tree-canvas", html)
        self.assertIn(reverse("api:admin-binary-tree"), html)

    def test_only_administrators_get_the_internal_id_used_for_the_view_details_link(self):
        self.assertEqual(selectors.binary_tree(None, self.root, 2)["root"]["id"], self.root.pk)
        member_view = selectors.binary_tree(self.root, self.root, 2)
        self.assertNotIn("id", member_view["root"])
        self.assertNotIn("id", member_view["root"]["left"])

    def test_the_admin_tree_page_knows_where_member_records_live(self):
        self.client.force_login(self.root.user)
        html = self.client.get(reverse("dashboard:network-tree")).content.decode()
        self.assertIn(f'data-detail-url="{reverse("dashboard:member-detail", args=[0])}"', html)
        member_html = self.client.get(reverse("portal:tree")).content.decode()
        self.assertNotIn("data-detail-url", member_html)  # members cannot open other members' records
