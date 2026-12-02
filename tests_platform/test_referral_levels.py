"""The referral levels pages: who is on each level and what each person has earned the member."""

from __future__ import annotations

from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from compensation.services import earnings
from tests_platform import factories as f

RATES = [500, 400, 300, 200, 100]


class Chain(TestCase):
    """root -> c0 -> c1 -> c2 -> c3 -> c4 -> c5, and c5 buys once (₹1,000)."""

    def setUp(self):
        self.root = f.root_member()
        self.chain = f.chain(self.root, 6)
        f.active_plan(self.root.user, referral=RATES)
        self.order = f.paid_order(self.chain[-1], f.product("1000.00"))


class ReferralLevelsPage(Chain):
    def page(self, who, **params):
        self.client.force_login(who.user)
        return self.client.get(reverse("portal:referrals"), params)

    def ref(self, who, **params):
        return self.page(who, **params).context["ref"]

    def numbered(self, who):
        return [tab for tab in self.ref(who)["tabs"] if not tab["is_all"]]

    def test_each_level_lists_the_people_at_that_depth(self):
        top = self.chain[0]
        for level in range(1, 6):
            people = self.ref(top, level=level)["people"]
            self.assertEqual([p["member_id"] for p in people], [self.chain[level].member_id])
        self.assertEqual([tab["people"] for tab in self.numbered(top)], [1, 1, 1, 1, 1])

    def test_the_all_tab_lists_everyone_below_with_their_level(self):
        data = self.ref(self.chain[0], level="all")
        self.assertEqual(
            [(p["member_id"], p["level"]) for p in data["people"]],
            [(m.member_id, i + 1) for i, m in enumerate(self.chain[1:])],
        )
        self.assertEqual((data["tabs"][0]["key"], data["tabs"][0]["people"]), ("all", 5))
        self.assertTrue(data["current"]["is_all"])

    def test_the_amount_shown_is_what_that_person_earned_me(self):
        top = self.chain[0]  # c5 is five levels down; the plan pays 1% there
        person = self.ref(top, level=5)["people"][0]
        self.assertEqual((person["member_id"], person["earned"]), (self.chain[5].member_id, 1000))
        self.assertEqual(self.ref(self.chain[4], level=1)["people"][0]["earned"], 5000)  # 5% of ₹1,000
        self.assertEqual(self.ref(top, level=1)["people"][0]["earned"], 0)  # c1 bought nothing

    def test_tabs_carry_the_level_total_the_plan_rate_and_the_grand_total(self):
        data = self.ref(self.chain[1])  # c5 is four levels down: 2%
        tabs = {tab["level"]: tab for tab in data["tabs"] if not tab["is_all"]}
        self.assertEqual((tabs[4]["earned"], tabs[4]["rate_bps"]), (2000, 200))
        self.assertEqual(tabs[1]["earned"], 0)
        self.assertEqual((data["total_earned"], data["total_held"]), (2000, 2000))  # still in the holding period

    def test_released_money_is_no_longer_held(self):
        earnings.release_due(now=timezone.now() + timedelta(days=1))
        data = self.ref(self.chain[4])
        self.assertEqual((data["total_earned"], data["total_held"]), (5000, 0))

    def test_a_member_sees_only_their_own_downline(self):
        shown = {p["member_id"] for p in self.ref(self.chain[2], level="all")["people"]}
        self.assertEqual(shown, {m.member_id for m in self.chain[3:]})
        self.assertNotIn(self.root.member_id, shown)

    def test_other_members_are_shown_by_short_name_only(self):
        person = self.ref(self.chain[0], level=1)["people"][0]
        first, last = self.chain[1].full_name.split()[0], self.chain[1].full_name.split()[-1]
        self.assertEqual(person["name"], f"{first} {last[0]}.")
        html = self.page(self.chain[0], level=1).content.decode()
        self.assertNotIn(self.chain[1].mobile, html)
        self.assertNotIn(self.chain[1].user.email, html)

    def test_an_unknown_level_falls_back_to_the_first(self):
        for value in ("0", "6", "abc", "-1", ""):
            self.assertEqual(self.ref(self.chain[0], level=value)["current"]["level"], 1, value)

    def test_retail_customers_are_not_counted_as_team(self):
        f.paid_order(None, f.product("1000.00"), referral_code=self.chain[1].referral_code)
        self.assertEqual(self.ref(self.chain[1])["total_earned"], 2000)  # only c5's purchase, not the retail sale

    def test_visitors_and_non_members_are_sent_away(self):
        self.client.logout()
        self.assertEqual(self.client.get(reverse("portal:referrals")).status_code, 302)
        self.client.force_login(get_user_model().objects.create_user("outsider", password=f.PASSWORD))
        self.assertRedirects(
            self.client.get(reverse("portal:referrals")), reverse("portal:join"), fetch_redirect_response=False
        )

    def test_the_page_is_linked_from_the_navigation_and_has_the_all_tab(self):
        html = self.page(self.chain[0]).content.decode()
        self.assertIn(reverse("portal:referrals"), html)
        self.assertIn("level-tab", html)
        self.assertIn("?level=all", html)


class AdminReferralsPage(Chain):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.root.user)  # the first member is the administrator
        self.url = reverse("dashboard:member-referrals")

    def test_it_starts_at_the_first_member_with_the_whole_network_under_them(self):
        response = self.client.get(self.url, {"level": "all"})
        self.assertEqual(response.status_code, 200)
        ref = response.context["blocks"][-1]["ref"]
        self.assertEqual({p["member_id"] for p in ref["people"]}, {m.member_id for m in self.chain})
        self.assertEqual(ref["tabs"][0]["people"], 6)
        self.assertIn("First member, the top of the network", response.content.decode())

    def test_names_are_in_full_and_every_person_links_to_their_own_referrals(self):
        html = self.client.get(self.url, {"level": 1}).content.decode()
        self.assertIn(self.chain[0].full_name, html)
        self.assertIn(f"?member={self.chain[0].member_id}", html)

    def test_any_member_can_be_opened_by_id_or_referral_code(self):
        for code in (self.chain[2].member_id, self.chain[2].referral_code.lower()):
            ref = self.client.get(self.url, {"member": code, "level": "all"}).context["blocks"][-1]["ref"]
            self.assertEqual({p["member_id"] for p in ref["people"]}, {m.member_id for m in self.chain[3:]})

    def test_the_amounts_are_what_that_member_earned(self):
        ref = self.client.get(self.url, {"member": self.chain[4].member_id, "level": 1}).context["blocks"][-1]["ref"]
        self.assertEqual(ref["people"][0]["earned"], 5000)

    def test_an_unknown_member_shows_the_first_member_with_a_message(self):
        response = self.client.get(self.url, {"member": "NOPE"}, follow=True)
        self.assertContains(response, "No member has that ID or code")
        self.assertContains(response, "First member, the top of the network")

    def test_the_sidebar_links_to_it(self):
        html = self.client.get(reverse("dashboard:member-list")).content.decode()
        self.assertIn(self.url, html)

    def test_a_plain_member_cannot_open_it(self):
        self.client.force_login(self.chain[0].user)
        self.assertNotEqual(self.client.get(self.url).status_code, 200)


class WithoutAPlan(TestCase):
    def test_people_are_listed_and_the_page_says_nothing_is_earned_yet(self):
        root = f.root_member()
        member = f.register(root, activated=True)
        f.register(member, activated=True)
        self.client.force_login(member.user)
        response = self.client.get(reverse("portal:referrals"), {"level": 1})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["ref"]["people"]), 1)
        self.assertEqual(response.context["ref"]["total_earned"], 0)
        self.assertIn("no active compensation plan", response.content.decode())
