"""Delhivery and Ship Next are switched off: no calls, no callbacks, no screen outside the Django admin."""

import re
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse

from delhivery.models import DelhiveryShipment
from indiapost.services import IndiaPostBookingError, book_shipment
from orders.models import Order, OrderStatus, OrderStatusHistory
from orders.services import transition_order_status
from shipnext.models import SendStatus, ShipNextShipment
from tests_platform import factories as f
from tests_platform.test_pages import ADMIN_PAGES

OFF = re.compile(r"delhivery|ship[ -]?next", re.IGNORECASE)
INDIA_POST_TASK = "indiapost.tasks.create_indiapost_shipment_for_order.delay"


class DetachedCourierTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.member = f.register(f.root_member(), activated=True)
        cls.admin = f.superuser()
        cls.item = f.product("500.00")
        # Two orders sent out before the couriers were switched off.
        cls.delhivery_order = f.paid_order(cls.member, cls.item)
        cls.shipnext_order = f.paid_order(cls.member, cls.item)
        Order.objects.filter(pk=cls.delhivery_order.pk).update(delivery_partner="delhivery")
        Order.objects.filter(pk=cls.shipnext_order.pk).update(delivery_partner="shipnext")
        DelhiveryShipment.objects.create(order=cls.delhivery_order, waybill_number="DL1234567890", tracking_status="In Transit")
        ShipNextShipment.objects.create(order=cls.shipnext_order, send_status=SendStatus.SENT, tracking_number="SN123456789")
        # Status notes the old callbacks wrote.
        for order, note in (
            (cls.delhivery_order, "Automatically updated via Delhivery webhook scan: In Transit"),
            (cls.shipnext_order, "Sent to Ship Next"),
        ):
            OrderStatusHistory.objects.create(order=order, from_status="confirmed", to_status="confirmed", note=note)

    def old_orders(self):
        return Order.objects.filter(pk__in=[self.delhivery_order.pk, self.shipnext_order.pk])

    def assert_never_mentions(self, url):
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200, url)
        found = OFF.search(response.content.decode())
        self.assertIsNone(found, f"{url} mentions {found and found.group()}")

    def test_their_callback_addresses_are_gone(self):
        for url in ("/delhivery/webhook/", "/delhivery/webhook", "/shipnext/webhook/", "/shipnext/webhook/3001"):
            with self.subTest(url=url):
                self.assertEqual(self.client.post(url, "{}", content_type="application/json").status_code, 404)

    def test_a_confirmed_order_goes_to_india_post_only(self):
        order, _payment = f.pending_order(self.member, self.item)
        with patch(INDIA_POST_TASK) as book, self.captureOnCommitCallbacks(execute=True):
            transition_order_status(order=order, new_status=OrderStatus.CONFIRMED, force=True)
        book.assert_called_once_with(order_id=order.pk)
        order.refresh_from_db()
        self.assertEqual(order.delivery_partner, "indiapost")

    def test_earlier_orders_show_no_courier_or_tracking(self):
        for order in self.old_orders():
            with self.subTest(partner=order.delivery_partner):
                self.assertEqual(
                    (order.get_delivery_partner(), order.tracking_number, order.tracking_url, order.carrier_display_name),
                    (None, None, "", "Standard Delivery"),
                )
                with self.assertRaisesMessage(IndiaPostBookingError, "another courier"):
                    book_shipment(order)

    def test_no_administrator_screen_mentions_them(self):
        self.client.force_login(self.admin)
        urls = [reverse(f"dashboard:{name}") for name in ADMIN_PAGES if not name.endswith("-export")]
        urls.append(reverse("dashboard:product-create"))
        for order in self.old_orders():
            urls += [reverse("dashboard:order-detail", args=[order.pk]), reverse("dashboard:order-invoice", args=[order.pk])]
        for url in urls:
            with self.subTest(url=url):
                self.assert_never_mentions(url)

    def test_no_customer_screen_mentions_them(self):
        self.client.force_login(self.member.user)
        urls = [reverse("orders:list"), reverse("cms:homepage"), reverse("core:shipping-policy"), reverse("portal:home")]
        for order in self.old_orders():
            urls += [
                reverse("orders:detail", args=[order.pk]),
                reverse("orders:tracking", args=[order.pk]),
                reverse("checkout:confirmation", args=[order.pk]),
            ]
        self.client.post(reverse("cart:add"), {"product_id": self.item.pk, "quantity": 1})
        urls.append(reverse("checkout:checkout"))
        for url in urls:
            with self.subTest(url=url):
                self.assert_never_mentions(url)

    def test_old_status_notes_are_reworded_on_screen_but_not_in_the_record(self):
        entry = self.delhivery_order.status_history.get(note__startswith="Automatically")
        self.assertEqual(entry.display_note, "Automatically updated via courier webhook scan: In Transit")
        self.assertIn("Delhivery", OrderStatusHistory.objects.get(pk=entry.pk).note)

    def test_entering_a_barcode_moves_an_earlier_order_to_india_post(self):
        self.client.force_login(self.admin)
        self.client.post(
            reverse("dashboard:order-tracking-update", args=[self.shipnext_order.pk]), {"waybill_number": "ET123456789IN"}
        )
        order = Order.objects.get(pk=self.shipnext_order.pk)
        self.assertEqual((order.delivery_partner, order.tracking_number), ("indiapost", "ET123456789IN"))

    def test_the_django_admin_still_shows_their_records(self):
        self.client.force_login(self.admin)
        for url, text in (
            ("/admin/delhivery/delhiveryshipment/", "DL1234567890"),
            ("/admin/shipnext/shipnextshipment/", "SN123456789"),
        ):
            with self.subTest(url=url):
                self.assertContains(self.client.get(url), text)

    def test_the_active_courier_can_only_be_india_post(self):
        from core.models import SiteSettings

        field = SiteSettings._meta.get_field("shipping_carrier")
        self.assertEqual(([value for value, _ in field.choices], field.default), (["indiapost"], "indiapost"))
        self.client.force_login(self.admin)
        self.assertNotContains(self.client.get(reverse("dashboard:settings")), "shipping_carrier")
