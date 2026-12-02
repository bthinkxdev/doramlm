"""The site opens on a dashboard, the store sits inside it, and the administrator names the project."""

from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse

from core.services import get_site_settings
from tests_platform import factories as f


class LandingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.root = f.root_member()
        cls.member = f.register(cls.root)

    def assert_lands_on(self, user, expected: str):
        if user is not None:
            self.client.force_login(user)
        self.assertRedirects(self.client.get("/"), reverse(expected), fetch_redirect_response=False)

    def test_visitors_are_asked_to_sign_in(self):
        self.assert_lands_on(None, "accounts:login")
        page = self.client.get(reverse("accounts:login"))
        # A way into the shop, but none of the shop's own header, search or cart.
        self.assertContains(page, reverse("cms:homepage"))
        self.assertNotContains(page, "jm-header")

    def test_each_kind_of_user_lands_on_their_own_dashboard(self):
        shopper = f.User.objects.create_user("shopper", password=f.PASSWORD)
        for user, expected in (
            (f.superuser(), "dashboard:home"),
            (self.member.user, "portal:home"),
            (shopper, "accounts:dashboard"),
        ):
            with self.subTest(expected=expected):
                self.assert_lands_on(user, expected)

    def test_signing_in_leads_to_the_dashboard(self):
        response = self.client.post(
            reverse("accounts:login"), {"identifier": self.member.user.username, "password": f.PASSWORD}
        )
        self.assertRedirects(response, reverse("portal:home"), fetch_redirect_response=False)

    def test_the_store_has_its_own_address_and_a_way_back(self):
        self.assertEqual(reverse("cms:homepage"), "/store/")
        self.client.force_login(self.member.user)
        page = self.client.get("/store/")
        self.assertContains(page, f'href="{reverse("home")}"')
        # Signing out only accepts a form post, so the store must not offer a plain link.
        self.assertContains(page, f'action="{reverse("accounts:logout")}"')
        self.assertNotContains(page, f'href="{reverse("accounts:logout")}"')

    def test_signing_out_returns_to_the_front_door(self):
        self.client.force_login(self.member.user)
        response = self.client.post(reverse("accounts:logout"))
        self.assertRedirects(response, reverse("home"), fetch_redirect_response=False)


class AdminDashboardTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.root = f.root_member()
        cls.admin = f.superuser()

    def test_the_store_is_one_menu_option(self):
        self.client.force_login(self.admin)
        home = self.client.get(reverse("dashboard:home"))
        self.assertContains(home, "Online store")
        self.assertContains(home, reverse("dashboard:store-home"))
        self.assertContains(home, '<details class="nav-group" >')  # closed on the dashboard
        inside = self.client.get(reverse("dashboard:product-list"))
        self.assertContains(inside, '<details class="nav-group" open>')

    def test_figures_and_store_overview_need_report_permission(self):
        user = f.User.objects.create_user("checker", password=f.PASSWORD)
        user.groups.add(Group.objects.get_or_create(name="ComplianceOfficer")[0])
        self.client.force_login(user)
        home = self.client.get(reverse("dashboard:home"))
        self.assertEqual((home.status_code, home.context["figures"], home.context["today"]), (200, [], None))
        self.assertNotContains(home, reverse("dashboard:store-home"))
        self.assertNotContains(home, reverse("dashboard:product-list"))
        self.assertEqual(self.client.get(reverse("dashboard:store-home")).status_code, 403)


class FirstRunTests(TestCase):
    def test_a_missing_first_member_is_pointed_out_until_it_exists(self):
        f.currency()
        self.client.force_login(f.superuser())
        self.assertContains(self.client.get(reverse("dashboard:home")), "bootstrap_root_member")
        f.root_member()
        self.assertNotContains(self.client.get(reverse("dashboard:home")), "bootstrap_root_member")


class ProjectNameTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.root = f.root_member()
        cls.admin = f.superuser()

    def save_settings(self, **changes):
        self.client.force_login(self.admin)
        site = get_site_settings()
        data = {
            "site_name": site.site_name, "primary_color": site.primary_color,
            "secondary_color": site.secondary_color, "font_family": site.font_family,
            "tax_rate_percent": site.tax_rate_percent, "cod_delivery_charge": site.cod_delivery_charge,
            "reason": "Test change",
            **changes,
        }
        return self.client.post(reverse("dashboard:settings"), data)

    def test_default_name(self):
        self.assertEqual(get_site_settings().site_name, "Dora LLM")
        self.assertEqual(self.root.member_id[:2], "DL")

    def test_a_new_name_appears_everywhere_at_once(self):
        self.assertEqual(self.save_settings(site_name="Sunrise Circle").status_code, 302)
        pages = [reverse("dashboard:home"), reverse("cms:homepage")]
        for url in pages:
            with self.subTest(url=url):
                self.assertContains(self.client.get(url), "Sunrise Circle")
        self.client.logout()
        self.assertContains(self.client.get(reverse("accounts:login")), "Sunrise Circle")
        manifest = self.client.get(reverse("manifest")).json()
        self.assertEqual((manifest["name"], manifest["start_url"]), ("Sunrise Circle", "/"))

    def test_member_id_prefix_applies_to_new_members_only(self):
        self.save_settings(member_id_prefix="sun")
        self.assertEqual(get_site_settings().member_id_prefix, "SUN")
        newcomer = f.register(self.root)
        self.root.refresh_from_db()
        self.assertTrue(newcomer.member_id.startswith("SUN0"))
        self.assertTrue(self.root.member_id.startswith("DL0"))

    def test_unusable_prefix_is_refused(self):
        for value in ("A1", "AB-C", "TOOLONG"):
            with self.subTest(value=value):
                self.assertEqual(self.save_settings(member_id_prefix=value).status_code, 200)
        self.assertEqual(get_site_settings().member_id_prefix, "DL")
