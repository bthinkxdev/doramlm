"""On the operations screens a form never sits in the page body: it opens in a pop-up from a button."""

from __future__ import annotations

import re

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from support import services as support
from compensation.services import plans
from tests_platform import factories as f

User = get_user_model()
DIALOG = re.compile(r"<dialog\b.*?</dialog>", re.S)
FORM = re.compile(r"<form\b[^>]*method=\"post\".*?</form>", re.S | re.I)
FIELD = re.compile(r"<(?:select|textarea)\b|<input\b(?![^>]*type=\"(?:hidden|submit)\")", re.I)


class PopupTests(TestCase):
    def setUp(self):
        self.root = f.root_member()
        self.member = f.register(self.root, activated=True)
        self.version = f.active_plan(self.root.user, referral=[500])
        self.order = f.paid_order(self.member, f.product("1000.00"))
        self.ticket = support.open_ticket(self.member.user, subject="Help", category="order", body="Where is my parcel?")
        self.client.force_login(self.root.user)

    def get(self, name, *args):
        response = self.client.get(reverse(f"dashboard:{name}", args=args))
        self.assertEqual(response.status_code, 200, name)
        return response.content.decode()

    def pages(self):
        return {
            "member-list": (), "member-detail": (self.member.pk,), "plan-list": (), "plan-version": (self.version.pk,),
            "commissions": (), "product-compensation": (), "token-policy": (), "payout-settings": (), "wallets": (),
            "system-events": (), "staff-list": (), "ticket-list": (), "ticket-detail": (self.ticket.pk,), "checks": (),
            "order-money": (self.order.pk,),
        }

    def test_no_page_shows_a_form_with_fields_outside_a_popup(self):
        for name, args in self.pages().items():
            html = DIALOG.sub("", self.get(name, *args))
            for form in FORM.findall(html):
                self.assertFalse(FIELD.search(form), f"{name} shows a form with fields in the page body")

    def test_the_member_page_opens_the_edit_form_from_a_button(self):
        html = self.get("member-detail", self.member.pk)
        self.assertRegex(html, r'<button type="button" class="btn btn-outline-primary" data-dialog-open="(dlg-page-\d+)">Edit profile</button>')
        popup = next(d for d in DIALOG.findall(html) if 'name="full_name"' in d)
        self.assertIn(">Edit profile</h2>", popup)
        self.assertIn('name="reason"', popup)
        self.assertNotIn('id="actions"', html)

    def test_settings_pages_show_what_is_set_and_change_it_in_a_popup(self):
        for name, label, value in (("token-policy", "Edit rules", "Minimum tokens per redemption"),
                                   ("payout-settings", "Edit limits and charges", "Minimum amount")):
            html = self.get(name)
            outside = DIALOG.sub("", html)
            self.assertIn(value, outside)
            self.assertIn(f">{label}</button>", outside)
            for form in FORM.findall(outside):
                self.assertFalse(FIELD.search(form), f"{name} shows its form in the page body")

    def test_a_plan_version_keeps_its_settings_visible_and_edits_them_in_popups(self):
        draft = plans.create_plan(code="draft1", name="Draft", actor=self.root.user)
        html = self.get("plan-version", draft.pk)
        for title in ("Edit rates and rows", "Edit plan settings"):
            self.assertIn(f">{title}</button>", DIALOG.sub("", html))
        self.assertIn("Settings", DIALOG.sub("", html))

    def test_the_order_page_edits_tracking_status_and_address_in_popups(self):
        html = self.get("order-detail", self.order.pk)
        outside = DIALOG.sub("", html)
        for ident in ("dlg-tracking", "dlg-status"):
            self.assertIn(f'data-dialog-open="{ident}"', html)
            self.assertIn(f'id="{ident}"', html)
        self.assertNotIn('name="waybill_number"', outside)
        self.assertNotIn('name="new_status"', outside)
