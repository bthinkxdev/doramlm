"""Adding a member: where they may be placed, who may choose, and what each person is allowed to see."""

from __future__ import annotations

from django.test import TestCase
from django.urls import reverse

from members.models import Member, MemberStatus
from network import selectors
from network.models import BinaryPosition, PlacementHistory
from tests_platform import factories as f


def payload(**overrides) -> dict:
    n = f.number()
    data = {
        "full_name": f"Added Person {n}",
        "email": f"added{n}@mail.test",
        "mobile": f"97{n:08d}",
        "username": f"added{n}",
        "password": f.PASSWORD,
        "accept_agreement": "true",
    }
    data.update(overrides)
    return data


class Tree(TestCase):
    """
    root ── left: A (activated) ── left: C
         └─ right: B (activated)

    So root and B's team are other people's, and A still has one free side (right).
    """

    def setUp(self):
        self.root = f.root_member()
        self.a = f.register(self.root, activated=True, preference="left")
        self.b = f.register(self.root, activated=True, preference="right")
        self.c = f.register(self.a, activated=True, preference="left")

    def add(self, adder, **overrides):
        self.client.force_login(adder.user)
        return self.client.post(reverse("api:add-member"), payload(**overrides))

    def slots(self, who, **params):
        self.client.force_login(who.user)
        return self.client.get(reverse("api:placement-slots"), params)


class VacantPositionTests(Tree):
    def test_the_list_stays_inside_the_members_own_team(self):
        ids = {slot["member_id"] for slot in selectors.open_slots(self.a)}
        self.assertEqual(ids, {self.a.member_id, self.c.member_id})  # not root, not B
        self.assertNotIn(self.root.member_id, ids)
        self.assertNotIn(self.b.member_id, ids)

    def test_full_members_are_left_out_and_free_sides_are_reported(self):
        slots = {slot["member_id"]: slot for slot in selectors.open_slots(self.a)}
        self.assertEqual(slots[self.a.member_id]["free"], ["R"])  # C took A's left
        self.assertEqual(slots[self.c.member_id]["free"], ["L", "R"])
        self.assertTrue(slots[self.a.member_id]["is_scope"])
        self.assertEqual(slots[self.c.member_id]["leg"], "L")
        self.assertNotIn(self.root.member_id, {s["member_id"] for s in selectors.open_slots(self.root)})  # root is full

    def test_the_scope_member_comes_first_and_search_narrows_the_list(self):
        self.assertEqual(selectors.open_slots(self.a)[0]["member_id"], self.a.member_id)
        by_id = selectors.open_slots(self.a, query=self.c.member_id)
        self.assertEqual([s["member_id"] for s in by_id], [self.c.member_id])
        by_name = selectors.open_slots(self.a, query=self.c.full_name.split()[-1])
        self.assertIn(self.c.member_id, {s["member_id"] for s in by_name})
        self.assertEqual(selectors.open_slots(self.a, query="no such person"), [])

    def test_members_see_short_names_and_staff_see_full_names(self):
        short = selectors.open_slots(self.a)[0]["name"]
        self.assertNotEqual(short, self.a.full_name)
        self.assertEqual(selectors.open_slots(self.a, full_name=True)[0]["name"], self.a.full_name)

    def test_results_are_bounded(self):
        self.assertLessEqual(len(selectors.open_slots(self.root, limit=1000)), 50)

    def test_the_api_lists_only_my_team(self):
        response = self.slots(self.a)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data["sponsor"]["is_me"])
        self.assertEqual({s["member_id"] for s in data["slots"]}, {self.a.member_id, self.c.member_id})

    def test_a_sponsor_outside_my_team_is_refused_and_nothing_is_listed(self):
        response = self.slots(self.a, sponsor=self.b.referral_code)
        self.assertEqual(response.status_code, 400)
        self.assertNotIn("slots", response.json())
        self.assertEqual(self.slots(self.a, sponsor=self.root.referral_code).status_code, 400)

    def test_a_sponsor_inside_my_team_narrows_the_list_to_their_team(self):
        data = self.slots(self.a, sponsor=self.c.referral_code).json()
        self.assertFalse(data["sponsor"]["is_me"])
        self.assertEqual({s["member_id"] for s in data["slots"]}, {self.c.member_id})

    def test_visitors_cannot_list_positions(self):
        self.client.logout()
        self.assertIn(self.client.get(reverse("api:placement-slots")).status_code, (401, 403))


class AddingTests(Tree):
    def test_one_free_side_is_chosen_automatically(self):
        response = self.add(self.a, parent_code=self.a.referral_code)
        self.assertEqual(response.status_code, 201, response.content)
        added = Member.objects.get(member_id=response.json()["member_id"])
        self.assertEqual((added.position.parent, added.position.side), (self.a, "R"))
        self.assertEqual(added.registered_by, self.a)
        self.assertEqual(added.sponsor_node.sponsor, self.a)  # the sponsor defaults to the member

    def test_two_free_sides_need_a_decision(self):
        response = self.add(self.a, parent_code=self.c.referral_code)
        self.assertEqual(response.status_code, 400)
        self.assertIn("side", response.json()["error"]["fields"])
        self.assertFalse(BinaryPosition.objects.filter(parent=self.c).exists())
        ok = self.add(self.a, parent_code=self.c.referral_code, side="R")
        self.assertEqual(ok.status_code, 201)
        self.assertEqual(BinaryPosition.objects.get(parent=self.c).side, "R")

    def test_a_chosen_side_that_is_taken_is_refused(self):
        response = self.add(self.a, parent_code=self.a.referral_code, side="L")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(BinaryPosition.objects.filter(parent=self.a).count(), 1)  # still only C

    def test_a_full_parent_is_refused_with_a_clear_reason(self):
        self.add(self.a, parent_code=self.a.referral_code)  # fills A
        response = self.add(self.a, parent_code=self.a.referral_code)
        self.assertEqual(response.status_code, 400)
        self.assertIn("parent_code", response.json()["error"]["fields"])

    def test_a_member_cannot_place_someone_outside_their_own_team(self):
        for outside in (self.b, self.root):
            response = self.add(self.a, parent_code=outside.referral_code, side="L")
            self.assertEqual(response.status_code, 400, outside)
            self.assertIn("parent_code", response.json()["error"]["fields"])
        self.assertEqual(Member.objects.count(), 4)

    def test_a_member_cannot_add_for_a_sponsor_outside_their_team(self):
        response = self.add(self.a, sponsor_code=self.b.referral_code)
        self.assertEqual(response.status_code, 400)
        self.assertIn("sponsor_code", response.json()["error"]["fields"])
        self.assertEqual(Member.objects.count(), 4)

    def test_a_sponsor_in_my_team_is_allowed_but_the_spot_must_be_in_their_team(self):
        inside = self.add(self.a, sponsor_code=self.c.referral_code, parent_code=self.c.referral_code, side="L")
        self.assertEqual(inside.status_code, 201, inside.content)
        added = Member.objects.get(member_id=inside.json()["member_id"])
        self.assertEqual(added.sponsor_node.sponsor, self.c)
        elsewhere = self.add(self.a, sponsor_code=self.c.referral_code, parent_code=self.a.referral_code)
        self.assertEqual(elsewhere.status_code, 400)  # A's spot is not inside C's team

    def test_without_a_chosen_spot_the_next_free_position_is_used(self):
        response = self.add(self.a)
        self.assertEqual(response.status_code, 201)
        added = Member.objects.get(member_id=response.json()["member_id"])
        history = PlacementHistory.objects.get(member=added)
        self.assertTrue(history.mode.startswith("auto"))
        self.assertTrue(added.position.path.startswith(self.a.position.path))

    def test_a_suspended_member_cannot_add(self):
        Member.objects.filter(pk=self.a.pk).update(status=MemberStatus.SUSPENDED)
        self.a.refresh_from_db()
        response = self.add(self.a, parent_code=self.a.referral_code)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(Member.objects.count(), 4)

    def test_a_visitor_cannot_add(self):
        self.client.logout()
        self.assertIn(self.client.post(reverse("api:add-member"), payload()).status_code, (401, 403))

    def test_public_joining_cannot_choose_an_exact_position(self):
        self.client.logout()
        response = self.client.post(
            reverse("api:register"),
            {**payload(sponsor_code=self.root.referral_code), "parent_code": self.b.referral_code, "side": "L"},
        )
        self.assertEqual(response.status_code, 201, response.content)
        history = PlacementHistory.objects.get(member__member_id=response.json()["member_id"])
        self.assertTrue(history.mode.startswith("auto"))  # the extra fields were ignored


class AdministratorTests(Tree):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.root.user)  # the administrator is the root member

    def test_the_picker_data_follows_the_typed_sponsor_and_shows_full_names(self):
        response = self.client.get(reverse("dashboard:member-slots"), {"sponsor": self.a.referral_code})
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual({s["member_id"] for s in data["slots"]}, {self.a.member_id, self.c.member_id})
        self.assertEqual(data["slots"][0]["name"], self.a.full_name)

    def test_a_sponsor_is_required(self):
        self.assertEqual(self.client.get(reverse("dashboard:member-slots")).status_code, 400)
        self.assertEqual(self.client.get(reverse("dashboard:member-slots"), {"sponsor": "NOPE"}).status_code, 400)

    def test_a_member_is_not_staff(self):
        self.client.force_login(self.a.user)
        self.assertNotEqual(self.client.get(reverse("dashboard:member-slots"), {"sponsor": self.a.referral_code}).status_code, 200)

    def test_the_register_form_places_under_the_chosen_member_with_the_only_free_side(self):
        data = payload(sponsor_code=self.a.referral_code, parent_code=self.a.referral_code, side="", accept_agreement="on")
        response = self.client.post(reverse("dashboard:member-register"), data)
        self.assertEqual(response.status_code, 302)
        added = Member.objects.order_by("-id").first()
        self.assertEqual((added.position.parent, added.position.side), (self.a, "R"))
        self.assertEqual(added.registered_by, self.root)

    def test_the_members_page_offers_a_pop_up_with_the_picker(self):
        html = self.client.get(reverse("dashboard:member-list")).content.decode()
        self.assertIn("data-dialog-open", html)
        self.assertIn("data-placer", html)
        self.assertIn(reverse("dashboard:member-slots"), html)

    def test_the_pop_up_starts_with_a_sponsor_so_the_positions_load_at_once(self):
        html = self.client.get(reverse("dashboard:member-list")).content.decode()
        self.assertIn(f'value="{self.root.referral_code}"', html)
        self.assertIn("actions.js?v=", html)  # a stale cached script cannot leave the button dead


class PortalPageTests(Tree):
    def test_my_network_has_the_add_button_and_a_picker_pointing_at_my_list(self):
        self.client.force_login(self.a.user)
        html = self.client.get(reverse("portal:network")).content.decode()
        self.assertIn("Add a member", html)
        self.assertIn(reverse("api:placement-slots"), html)
        self.assertIn(f'value="{self.a.referral_code}"', html)
