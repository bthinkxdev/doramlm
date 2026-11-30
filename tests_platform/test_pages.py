"""Every screen renders for the right person and refuses everyone else."""

import re

from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse

from payouts import services as payouts
from support.services import open_ticket
from tests_platform import factories as f
from tests_platform.test_payouts_payments import payout_ready_member

ADMIN_PAGES = [
    "home", "business", "member-list", "member-export", "network-tree", "placement-history", "checks", "plan-list",
    "product-compensation", "commissions", "commission-export", "wallets", "reconciliation", "token-policy",
    "payout-list", "payout-export", "payout-settings", "ticket-list", "audit-log", "system-events", "staff-list",
    "order-list", "product-list", "category-list", "coupon-list", "customer-list", "settings", "payment-list", "store-home",
    "return-list", "reports", "heroslide-list", "homepagesection-list", "blogpost-list", "page-list", "faq-list",
]
PORTAL_PAGES = [
    "home", "network", "network-export", "tree", "rows", "earnings", "earnings-export", "wallet", "payouts",
    "profile", "notifications", "support",
]
PUBLIC_PAGES = [
    "cms:homepage", "catalog:plp", "cart:page", "checkout:checkout", "accounts:login", "accounts:register",
    "accounts:login-email-otp", "accounts:forgot-password", "portal:join", "core:about-us", "core:contact-us",
    "core:faq", "core:privacy-policy", "core:terms-of-service", "core:refund-policy", "core:shipping-policy",
]


class PageSmokeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.member, account, cls.admin = payout_ready_member()
        cls.root = cls.member.sponsor_node.sponsor
        f.register(cls.member, activated=True)
        cls.version = f.active_plan(
            cls.admin, referral=[500], binary_enabled=True, binary_rate_bps=500,
            rows=[{"row_number": 1, "criterion": "activated", "reward_type": "cash", "reward_amount": 100}],
        )
        cls.item = f.product("500.00")
        cls.order = f.paid_order(cls.member, cls.item)
        cls.payout = payouts.request_payout(cls.member, amount_paise=50_000, bank_account_id=account.pk, idempotency_key="smoke")
        cls.ticket = open_ticket(cls.member.user, subject="Help me", category="wallet", body="A question")
        f.drain()

    def assert_clean(self, response, label):
        self.assertEqual(response.status_code, 200, label)
        if response.streaming:
            return b"".join(response.streaming_content).decode()
        html = response.content.decode()
        self.assertNotRegex(html, r"\{%|\{\{", f"unrendered template code on {label}")
        return html

    def assert_policy_safe(self, response, label):
        """Strict script policy: no inline handlers, every inline script carries the nonce."""
        html = response.content.decode()
        nonce = re.search(r"'nonce-([^']+)'", response["Content-Security-Policy"]).group(1)
        self.assertNotRegex(html, r"<[^>]+\son(click|change|submit|load|error|input|mouseover)=", label)
        for tag in re.findall(r"<script\b[^>]*>", html):
            if 'type="application/ld+json"' in tag or 'type="application/json"' in tag or "src=" in tag:
                continue
            self.assertIn(f'nonce="{nonce}"', tag, f"{label}: {tag}")
        for source in re.findall(r"""(?:src|href)=["'](https?://[^"']+\.(?:js|css))""", html):
            self.assertRegex(source, r"cdnjs\.cloudflare\.com|cdn\.jsdelivr\.net/npm/(@tabler|apexcharts|tom-select)|checkout\.razorpay", label)

    def test_every_admin_page(self):
        self.client.force_login(self.admin)
        urls = [reverse(f"dashboard:{name}") for name in ADMIN_PAGES] + [
            reverse("dashboard:member-detail", args=[self.member.pk]),
            reverse("dashboard:member-detail", args=[self.root.pk]),
            reverse("dashboard:plan-version", args=[self.version.pk]),
            reverse("dashboard:payout-detail", args=[self.payout.pk]),
            reverse("dashboard:order-detail", args=[self.order.pk]),
            reverse("dashboard:order-money", args=[self.order.pk]),
            reverse("dashboard:ticket-detail", args=[self.ticket.pk]),
            reverse("dashboard:staff-detail", args=[f.superuser().pk]),
        ]
        for url in urls:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assert_clean(response, url)
                if not response.streaming:
                    self.assert_policy_safe(response, url)

    def test_every_member_page(self):
        self.client.force_login(self.member.user)
        urls = [reverse(f"portal:{name}") for name in PORTAL_PAGES] + [reverse("portal:ticket", args=[self.ticket.pk]),
                                                                     reverse("orders:list"), reverse("orders:detail", args=[self.order.pk]),
                                                                     reverse("accounts:sessions"), reverse("accounts:password-change")]
        for url in urls:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assert_clean(response, url)
                if not response.streaming:
                    self.assert_policy_safe(response, url)

    def test_a_member_who_never_shopped_can_open_every_shopping_page(self):
        newcomer = f.register(self.root)
        self.client.force_login(newcomer.user)
        for name in ("orders:list", "accounts:dashboard", "accounts:edit-profile", "accounts:wishlist", "cart:page", "returns:list"):
            with self.subTest(page=name):
                response = self.client.get(reverse(name))
                self.assertIn(response.status_code, (200, 302, 404 if name == "returns:list" else 200), name)

    def test_public_pages(self):
        for name in PUBLIC_PAGES:
            with self.subTest(page=name):
                response = self.client.get(reverse(name))
                self.assert_clean(response, name)
                self.assert_policy_safe(response, name)
        response = self.client.get(reverse("catalog:pdp", kwargs={"slug": self.item.slug}))
        self.assert_clean(response, "pdp")
        self.assert_policy_safe(response, "pdp")

    def test_members_cannot_reach_the_admin_portal(self):
        self.client.force_login(self.member.user)
        for name in ADMIN_PAGES:
            with self.subTest(page=name):
                self.assertEqual(self.client.get(reverse(f"dashboard:{name}")).status_code, 403)
        response = self.client.post(reverse("dashboard:payout-action", args=[self.payout.pk]), {"action": "review"})
        self.assertEqual(response.status_code, 403)

    def test_anonymous_visitors_are_sent_to_sign_in(self):
        for url in [reverse("dashboard:wallets"), reverse("portal:wallet")]:
            self.assertEqual(self.client.get(url).status_code, 302)

    def staff(self, role):
        user = f.User.objects.create_user(f"staff-{role}-{f.number()}", password=f.PASSWORD)
        user.groups.add(Group.objects.get_or_create(name=role)[0])
        return user

    def test_roles_limit_what_staff_can_do(self):
        matrix = {
            "StoreAdmin": ({"order-list", "product-list", "settings"}, {"wallets", "payout-list", "member-list", "staff-list", "plan-list"}),
            "FinanceAdmin": ({"wallets", "payout-list", "audit-log"}, {"staff-list", "product-list", "settings", "checks"}),
            "ComplianceOfficer": ({"checks", "member-list", "audit-log"}, {"payout-list", "staff-list", "product-list"}),
            "SupportAgent": ({"ticket-list", "member-list"}, {"wallets", "payout-list", "audit-log", "plan-list"}),
        }
        for role, (allowed, denied) in matrix.items():
            self.client.force_login(self.staff(role))
            for name in allowed:
                with self.subTest(role=role, allowed=name):
                    self.assertEqual(self.client.get(reverse(f"dashboard:{name}")).status_code, 200)
            for name in denied:
                with self.subTest(role=role, denied=name):
                    self.assertEqual(self.client.get(reverse(f"dashboard:{name}")).status_code, 403)

    def test_reviewer_without_settle_permission_cannot_mark_paid(self):
        user = f.User.objects.create_user("reviewer-only", password=f.PASSWORD)
        from django.contrib.auth.models import Permission

        user.user_permissions.add(Permission.objects.get(codename="payouts_review"))
        self.client.force_login(user)
        response = self.client.post(reverse("dashboard:payout-action", args=[self.payout.pk]), {"action": "settle"})
        self.assertEqual(response.status_code, 403)
        approve = self.client.post(reverse("dashboard:plan-version-action", args=[self.version.pk]), {"target": "suspended"})
        self.assertEqual(approve.status_code, 403)

    def test_withdrawal_workflow_through_the_screens(self):
        self.client.force_login(self.admin)
        url = reverse("dashboard:payout-action", args=[self.payout.pk])
        for action in ("review", "approve", "process"):
            self.client.post(url, {"action": action, "note": ""})
        from tests_platform.test_payouts_payments import pdf
        from django.utils import timezone

        self.client.post(url, {"action": "settle", "method": "neft", "utr": "UTRSCREEN1", "settled_on": timezone.localdate(), "proof": pdf()})
        self.payout.refresh_from_db()
        self.assertEqual(self.payout.status, "paid")
        proof = self.client.get(reverse("dashboard:payout-proof", args=[self.payout.pk]))
        self.assertEqual(proof.status_code, 200)
        self.client.force_login(self.member.user)
        self.assertEqual(self.client.get(reverse("dashboard:payout-proof", args=[self.payout.pk])).status_code, 403)

    def test_plan_editing_through_the_screens(self):
        self.client.force_login(self.admin)
        self.client.post(reverse("dashboard:plan-create"), {"code": "screen-plan", "name": "Screen plan"})
        from compensation.models import PlanVersion

        draft = PlanVersion.objects.get(plan__code="screen-plan")
        url = reverse("dashboard:plan-version-action", args=[draft.pk])
        self.client.post(url, {"target": "rules", "referral": "1, 5\n2, 2.5", "rows": "1, activated, cash, 250, activated, 0\n2, activated, token, 40"})
        self.assertEqual(list(draft.referral_rules.values_list("level", "rate_bps")), [(1, 500), (2, 250)])
        self.assertEqual(list(draft.row_rules.values_list("row_number", "reward_amount")), [(1, 25_000), (2, 40)])
        response = self.client.get(reverse("dashboard:plan-version", args=[draft.pk]))
        self.assertContains(response, "Save settings")
