"""Wherever the admin tables name a member, the person can be opened from there."""

from __future__ import annotations

from django.test import TestCase
from django.urls import reverse

from tests_platform import factories as f


class MemberLinks(TestCase):
    """root -> a -> b, so b's sponsor is a."""

    def setUp(self):
        self.root = f.root_member()
        self.a = f.register(self.root, activated=True)
        self.b = f.register(self.a, activated=True)
        self.client.force_login(self.root.user)

    def detail(self, member) -> str:
        return reverse("dashboard:member-detail", args=[member.pk])

    def test_the_members_list_links_the_photo_and_name_and_the_sponsor(self):
        html = self.client.get(reverse("dashboard:member-list")).content.decode()
        # picture and name sit inside one link to the member's record
        self.assertIn(f'<a href="{self.detail(self.b)}" class="person person--inline">', html)
        # the sponsor column opens the person who referred them, shown with a picture, name and ID
        sponsor_link = f'<a href="{self.detail(self.a)}" class="person person--inline">'
        self.assertIn(sponsor_link, html)
        self.assertIn(f"{self.a.full_name} ({self.a.member_id})", html)
        # the sponsor is secondary information: labelled "Referred by", drawn small
        self.assertIn(f'class="person person--inline person--small"', html)
        self.assertIn("Referred by", html)
        self.assertNotIn(">Sponsor<", html)

    def test_the_first_member_has_no_sponsor_to_open(self):
        html = self.client.get(reverse("dashboard:member-list"), {"q": self.root.member_id}).content.decode()
        self.assertIn("Root", html)

    def test_placement_history_links_the_member(self):
        html = self.client.get(reverse("dashboard:placement-history")).content.decode()
        self.assertIn(f'href="{self.detail(self.b)}"', html)

    def test_a_cell_without_a_link_still_renders_a_status_pill(self):
        html = self.client.get(reverse("dashboard:member-list")).content.decode()
        self.assertIn("ops-tone-ok", html)
