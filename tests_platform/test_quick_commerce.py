"""The quick-commerce storefront: ADD buttons, the cart behind them, categories and product cards."""

from django.test import TestCase
from django.urls import reverse

from cart.models import Cart, CartItem
from catalog.category_icons import CATEGORY_ICONS, icon_for
from catalog.models import Category, ProductVariant
from tests_platform import factories as f


class QuickAddTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        f.currency()
        cls.item = f.product("80.00", stock=5)

    def set(self, quantity, **extra):
        return self.client.post(reverse("cart:set"), {"product_id": self.item.pk, "quantity": quantity, **extra})

    def test_quantity_is_set_not_added_and_zero_removes(self):
        for quantity in (1, 3, 3):
            data = self.set(quantity).json()
        self.assertEqual((data["count"], data["lines"][0]["quantity"], data["error"]), (3, 3, ""))
        self.assertIn("240", data["subtotal"])
        self.assertEqual(CartItem.objects.get().quantity, 3)
        data = self.set(0).json()
        self.assertEqual((data["count"], data["lines"], data["subtotal"]), (0, [], ""))
        self.assertFalse(CartItem.objects.exists())

    def test_stock_is_enforced_and_the_cart_keeps_its_quantity(self):
        self.set(2)
        data = self.set(6).json()
        self.assertIn("Only 5", data["error"])
        self.assertEqual((data["count"], CartItem.objects.get().quantity), (2, 2))
        self.assertNotIn("event", data)

    def test_bad_input_is_refused(self):
        for quantity in (-1, "many", 100000):
            with self.subTest(quantity=quantity):
                self.assertEqual(self.set(quantity).status_code, 400)
        self.assertEqual(self.client.post(reverse("cart:set"), {"product_id": 999999, "quantity": 1}).status_code, 404)
        self.assertEqual(self.client.get(reverse("cart:set")).status_code, 405)
        self.assertFalse(CartItem.objects.exists())

    def test_the_change_needs_a_csrf_token(self):
        from django.test import Client

        strict = Client(enforce_csrf_checks=True)
        response = strict.post(reverse("cart:set"), {"product_id": self.item.pk, "quantity": 1})
        self.assertEqual(response.status_code, 403)

    def test_each_visitor_sees_only_their_own_cart(self):
        from django.test import Client

        self.set(2)
        stranger = Client()
        self.assertEqual(stranger.get(reverse("cart:status")).json()["count"], 0)
        self.assertEqual(self.client.get(reverse("cart:status")).json()["count"], 2)
        self.assertEqual(Cart.objects.filter(items__isnull=False).distinct().count(), 1)

    def test_packs_are_separate_lines(self):
        small = ProductVariant.objects.create(
            product=self.item, variant_type="packaging", name="500 ml", base_price="50", mrp="55",
            purchase_price="30", sku_suffix="S", stock_quantity=4,
        )
        large = ProductVariant.objects.create(
            product=self.item, variant_type="packaging", name="1 L", base_price="90", mrp="100",
            purchase_price="60", sku_suffix="L", stock_quantity=4,
        )
        self.set(1, variant_id=small.pk)
        data = self.set(2, variant_id=large.pk).json()
        self.assertEqual(
            sorted((line["variant_id"], line["quantity"]) for line in data["lines"]),
            sorted([(small.pk, 1), (large.pk, 2)]),
        )


class StorefrontThemeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        f.currency()
        cls.category = Category.objects.create(name="Floor Cleaners", slug="floor-cleaners")
        cls.item = f.product("80.00", stock=5)
        cls.item.category = cls.category
        cls.item.pack_size = "975 ml"
        cls.item.mrp = "100.00"
        cls.item.save()

    def test_the_card_shows_pack_size_saving_and_an_add_button(self):
        page = self.client.get(reverse("catalog:plp"))
        for text in ("975 ml", "20% OFF", "data-qc-add", f'data-product-id="{self.item.pk}"'):
            self.assertContains(page, text)

    def test_home_offers_categories_with_icons_and_the_discounted_products(self):
        page = self.client.get(reverse("cms:homepage"))
        self.assertContains(page, "Shop by category")
        self.assertContains(page, "icons.svg#cleaning")
        self.assertContains(page, "Offers")
        self.assertContains(page, "data-qc-cartbar")

    def test_cart_and_checkout_hide_the_category_strip_and_cart_bar(self):
        for name in ("cart:page", "checkout:checkout"):
            with self.subTest(page=name):
                page = self.client.get(reverse(name))
                self.assertNotContains(page, "qc-strip")
                self.assertNotContains(page, "data-qc-cartbar")

    def test_the_listing_heading_appears_once_until_a_filter_redraws_it(self):
        url = reverse("catalog:plp")
        self.assertContains(self.client.get(url), 'id="jm-page-title"', count=1)
        self.assertContains(self.client.get(url, HTTP_HX_REQUEST="true"), 'hx-swap-oob="true"')

    def test_a_product_without_a_picture_shows_the_placeholder(self):
        self.assertContains(self.client.get(self.item.get_absolute_url()), "product-placeholder.svg")

    def test_no_delivery_time_is_promised(self):
        for url in (reverse("cms:homepage"), reverse("catalog:plp"), self.item.get_absolute_url()):
            self.assertNotRegex(self.client.get(url).content.decode(), r"(?i)\d+\s*(min|minute|hour)s?\b.{0,20}deliver")

    def test_icons_are_chosen_from_the_name_unless_the_administrator_picks_one(self):
        expected = {
            "Floor Cleaners": "cleaning", "Dishwash": "cleaning", "Detergent & Fabric Care": "laundry",
            "Kitchen Needs": "kitchen", "Mosquito Repellents": "pest", "Pooja Items": "pooja",
            "Rice, Atta & Dal": "staples", "Personal Care": "personal", "Storage Containers": "storage",
            "Something Else": "basket",
        }
        for name, icon in expected.items():
            with self.subTest(name=name):
                self.assertEqual(icon_for(Category(name=name)), icon)
        self.assertEqual(icon_for(Category(name="Floor Cleaners", icon="tools")), "tools")

    def test_every_icon_exists_in_the_icon_file(self):
        from django.conf import settings

        sprite = (settings.BASE_DIR / "static" / "store" / "icons.svg").read_text(encoding="utf-8")
        for key, _label in CATEGORY_ICONS:
            self.assertIn(f'<symbol id="{key}"', sprite, key)

    def test_an_administrator_sets_the_icon_and_pack_size(self):
        self.client.force_login(f.superuser())
        self.assertContains(self.client.get(reverse("dashboard:category-create")), 'name="icon"')
        self.assertContains(self.client.get(reverse("dashboard:product-update", args=[self.item.pk])), 'name="pack_size"')
