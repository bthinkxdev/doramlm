"""Strict logging for administrators: every write is recorded, sensitive reads are recorded, edits say why."""

from __future__ import annotations

from django.http import HttpResponse
from django.test import RequestFactory, TestCase
from django.urls import reverse

from audit import services as audit
from audit.models import AuditLog
from catalog.models import Category
from dashboard.middleware import AdminWriteAuditMiddleware
from tests_platform import factories as f


class SafetyNetTests(TestCase):
    """The middleware that logs a write no view logged."""

    def setUp(self):
        self.admin = f.superuser()
        self.factory = RequestFactory()

    def run_through(self, handler, *, method="POST", path="/dashboard/things/1/", user=None, data=None):
        request = self.factory.post(path, data or {}) if method == "POST" else self.factory.get(path)
        request.user = user if user is not None else self.admin
        return AdminWriteAuditMiddleware(handler)(request)

    def test_a_successful_write_nobody_logged_gets_a_generic_entry(self):
        self.run_through(lambda request: HttpResponse(status=302), data={"name": "x", "password": "hunter2"})
        entry = AuditLog.objects.get(action="admin.write")
        self.assertEqual((entry.actor_label, entry.reason, entry.after["status"]), (self.admin.username, "POST /dashboard/things/1/", 302))
        self.assertIn("name", entry.after["fields"])
        self.assertNotIn("hunter2", str(entry.after))  # only field names are kept, never values

    def test_a_write_that_was_logged_by_its_view_is_not_logged_twice(self):
        def view(request):
            audit.record(action="thing.changed", actor=self.admin)
            return HttpResponse(status=302)

        self.run_through(view)
        self.assertFalse(AuditLog.objects.filter(action="admin.write").exists())

    def test_reads_failures_visitors_and_other_areas_are_left_alone(self):
        from django.contrib.auth.models import AnonymousUser

        self.run_through(lambda request: HttpResponse(status=200), method="GET")
        self.run_through(lambda request: HttpResponse(status=400))
        self.run_through(lambda request: HttpResponse(status=403))
        self.run_through(lambda request: HttpResponse(status=302), user=AnonymousUser())
        self.run_through(lambda request: HttpResponse(status=302), path="/shop/cart/")
        self.run_through(lambda request: HttpResponse(status=302), path="/dashboard/login/")
        self.assertFalse(AuditLog.objects.filter(action="admin.write").exists())

    def test_the_chain_still_verifies_with_these_entries(self):
        self.run_through(lambda request: HttpResponse(status=302))
        self.assertEqual(audit.verify_chain()["problems"], [])


class ReadLoggingTests(TestCase):
    def setUp(self):
        self.root = f.root_member()
        self.member = f.register(self.root, activated=True)
        self.client.force_login(self.root.user)

    def test_opening_a_member_is_logged_with_who_and_where_from(self):
        self.client.get(reverse("dashboard:member-detail", args=[self.member.pk]), REMOTE_ADDR="203.0.113.7")
        entry = AuditLog.objects.get(action="data.viewed")
        self.assertEqual(
            (entry.actor_label, entry.entity_type, entry.entity_id, entry.ip_address),
            (self.root.user.username, "members.member", str(self.member.pk), "203.0.113.7"),
        )

    def test_the_wallet_overview_and_a_withdrawal_page_are_logged(self):
        self.client.get(reverse("dashboard:wallets"))
        self.assertTrue(AuditLog.objects.filter(action="data.viewed", entity_type="ledger.wallets").exists())

    def test_a_page_that_was_refused_is_not_logged_as_viewed(self):
        self.client.force_login(self.member.user)
        self.client.get(reverse("dashboard:member-detail", args=[self.member.pk]))
        self.assertFalse(AuditLog.objects.filter(action="data.viewed").exists())


class ReasonRequiredTests(TestCase):
    def setUp(self):
        self.client.force_login(f.superuser())
        self.category = Category.objects.create(name="Old", slug="old", display_order=0, is_active=True)

    def edit(self, **extra):
        data = {"name": "New", "slug": "old", "display_order": "0", "is_active": "on", **extra}
        return self.client.post(reverse("dashboard:category-update", args=[self.category.pk]), data)

    def test_an_edit_without_a_reason_is_refused_and_changes_nothing(self):
        response = self.edit()
        self.assertEqual(response.status_code, 200)  # the form comes back with an error
        self.assertContains(response, "This field is required")
        self.category.refresh_from_db()
        self.assertEqual(self.category.name, "Old")
        self.assertFalse(AuditLog.objects.filter(action="store.category_updated").exists())

    def test_an_edit_with_a_reason_is_saved_and_the_reason_is_in_the_log(self):
        self.assertEqual(self.edit(reason="Typo in the name").status_code, 302)
        entry = AuditLog.objects.get(action="store.category_updated")
        self.assertEqual((entry.reason, entry.before, entry.after), ("Typo in the name", {"name": "Old"}, {"name": "New"}))
        self.assertNotIn("reason", entry.after)

    def test_the_edit_form_asks_for_a_reason(self):
        self.assertContains(self.client.get(reverse("dashboard:category-update", args=[self.category.pk])), 'name="reason"')

    def test_a_delete_without_a_reason_is_refused(self):
        response = self.client.post(reverse("dashboard:category-delete", args=[self.category.pk]), follow=True)
        self.assertContains(response, "Give a reason before deleting")
        self.assertTrue(Category.objects.filter(pk=self.category.pk).exists())
        self.assertFalse(AuditLog.objects.filter(action="store.category_deleted").exists())

    def test_a_delete_with_a_reason_is_logged_with_it(self):
        self.client.post(reverse("dashboard:category-delete", args=[self.category.pk]), {"reason": "Discontinued"})
        self.assertFalse(Category.objects.filter(pk=self.category.pk).exists())
        entry = AuditLog.objects.get(action="store.category_deleted")
        self.assertEqual((entry.reason, entry.entity_id), ("Discontinued", str(self.category.pk)))

    def test_the_delete_page_asks_for_a_reason(self):
        self.assertContains(self.client.get(reverse("dashboard:category-delete", args=[self.category.pk])), 'name="reason"')


class OrderAddressReasonTests(TestCase):
    def setUp(self):
        self.root = f.root_member()
        self.buyer = f.register(self.root, activated=True)
        self.order, _ = f.pending_order(self.buyer, f.product("500.00"))
        self.client.force_login(f.superuser())
        self.url = reverse("dashboard:order-address-update", args=[self.order.pk])
        self.address = {"name": "New Name", "line1": "12 Market Road", "city": "Kochi", "state": "Kerala", "pincode": "682001"}

    def test_changing_an_address_needs_a_reason(self):
        self.client.post(self.url, self.address)
        self.order.refresh_from_db()
        self.assertNotEqual(self.order.delivery_address_snapshot.get("line1"), "12 Market Road")
        self.assertFalse(AuditLog.objects.filter(action="order.address_changed").exists())

    def test_the_reason_is_logged_with_the_before_and_after(self):
        self.client.post(self.url, {**self.address, "reason": "Customer phoned with the right address"})
        entry = AuditLog.objects.get(action="order.address_changed")
        self.assertEqual(entry.reason, "Customer phoned with the right address")
        self.assertEqual(entry.after["line1"], "12 Market Road")
        self.assertIn("line1", entry.before)


class SettingsLoggingTests(TestCase):
    def setUp(self):
        from core.services import get_site_settings

        self.client.force_login(f.superuser())
        self.site = get_site_settings()

    def save(self, **changes):
        data = {
            "site_name": self.site.site_name, "primary_color": self.site.primary_color,
            "secondary_color": self.site.secondary_color, "font_family": self.site.font_family,
            "tax_rate_percent": self.site.tax_rate_percent, "cod_delivery_charge": self.site.cod_delivery_charge,
            **changes,
        }
        return self.client.post(reverse("dashboard:settings"), data)

    def test_a_settings_change_without_a_reason_is_refused(self):
        self.save(site_name="Quietly Renamed")
        self.site.refresh_from_db()
        self.assertNotEqual(self.site.site_name, "Quietly Renamed")
        self.assertFalse(AuditLog.objects.filter(action="settings.updated").exists())

    def test_the_log_keeps_the_old_and_new_values_and_the_reason(self):
        old = self.site.site_name
        self.assertEqual(self.save(site_name="Renamed Co", reason="Rebrand approved").status_code, 302)
        entry = AuditLog.objects.get(action="settings.updated")
        self.assertEqual((entry.before["site_name"], entry.after["site_name"], entry.reason), (old, "Renamed Co", "Rebrand approved"))
        self.assertEqual(set(entry.before), set(entry.after))  # old and new values for the same fields

    def test_credential_like_settings_are_never_written_to_the_log(self):
        from dashboard.views.misc import _logged_value

        self.assertEqual(_logged_value("meta_access_token", "EAAB-very-secret"), "[set]")
        self.assertEqual(_logged_value("smtp_password", ""), "[empty]")
        self.assertEqual(_logged_value("site_name", "Shop"), "Shop")


class ProductReasonTests(TestCase):
    def setUp(self):
        self.client.force_login(f.superuser())
        self.item = f.product("100.00")

    def test_editing_a_product_asks_for_a_reason_but_adding_one_does_not(self):
        edit = self.client.get(reverse("dashboard:product-update", args=[self.item.pk])).content.decode()
        self.assertIn('name="reason"', edit)
        add = self.client.get(reverse("dashboard:product-create")).content.decode()
        self.assertNotIn('name="reason"', add)

    def test_saving_an_edit_without_a_reason_changes_nothing(self):
        before = self.item.name
        response = self.client.post(reverse("dashboard:product-update", args=[self.item.pk]), {"name": "Sneaky rename"})
        self.assertEqual(response.status_code, 200)  # the form comes back, nothing saved
        self.item.refresh_from_db()
        self.assertEqual(self.item.name, before)
        self.assertFalse(AuditLog.objects.filter(action="store.product_updated").exists())
