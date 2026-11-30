"""Tests for the Razorpay browser-redirect checkout callback."""

from __future__ import annotations

import hashlib
import hmac
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.services import register_customer_email
from cart.models import Cart, CartItem
from catalog.models import Category, Product
from checkout.services import create_checkout_session, place_order
from core.models import Currency
from orders.models import Order, OrderStatus, OrderStatusHistory
from payments.models import PaymentStatus, PaymentTransaction


@override_settings(RAZORPAY_KEY_ID="rzp_test_key", RAZORPAY_KEY_SECRET="test-secret")
class RazorpayCallbackViewTests(TestCase):
    """
    A signed browser return only identifies a Razorpay order. The order is confirmed only when
    the provider reports that payment captured for that order and amount.
    """

    def setUp(self) -> None:
        self.currency, _ = Currency.objects.get_or_create(
            code="INR",
            defaults={"symbol": "₹", "exchange_rate_to_base": "1.00000000", "is_default": True},
        )
        self.profile = register_customer_email(
            email="callback-test@example.com",
            password="testpass12345",
            name="Callback Test",
        )
        category = Category.objects.create(name="Test Category", slug="test-category")
        self.product = Product.objects.create(
            name="Test Yarn",
            slug="test-yarn",
            sku="SKU-TEST-CB-1",
            category=category,
            base_price="500.00",
            mrp="500.00",
            purchase_price="300.00",
            stock_quantity=100,
        )
        self._courier_patch = patch("indiapost.tasks.create_indiapost_shipment_for_order.delay")
        self._courier_patch.start()
        self.addCleanup(self._courier_patch.stop)

        cart = Cart.objects.create(customer_profile=self.profile, currency=self.currency)
        CartItem.objects.create(
            cart=cart,
            product=self.product,
            quantity=1,
            unit_price_at_add=self.product.base_price,
        )
        session = create_checkout_session(cart=cart, customer_profile=self.profile)
        self.order = place_order(
            checkout_session_id=session.pk,
            idempotency_key="callback-test-order-1",
            gateway_key="razorpay_upi",
            customer_profile=self.profile,
        )
        self.tx = PaymentTransaction.objects.create(
            order=self.order,
            gateway_key="razorpay_upi",
            amount=self.order.total_amount,
            currency=self.order.currency,
            status=PaymentStatus.PENDING,
            external_intent_id="order_rzp_test_1",
        )
        self.callback_url = reverse("checkout:razorpay-callback")

    def post_return(self, *, signature=None, razorpay_order_id="order_rzp_test_1", **extra):
        payment_id = "pay_real"
        if signature is None:
            signature = hmac.new(
                b"test-secret", f"{razorpay_order_id}|{payment_id}".encode(), hashlib.sha256
            ).hexdigest()
        return self.client.post(
            self.callback_url,
            data={
                "razorpay_payment_id": payment_id,
                "razorpay_order_id": razorpay_order_id,
                "razorpay_signature": signature,
                **extra,
            },
        )

    def provider_payment(self, status="captured", **overrides):
        return {
            "id": "pay_real",
            "order_id": "order_rzp_test_1",
            "amount": 50000,
            "currency": "INR",
            "status": status,
            **overrides,
        }

    def assert_untouched(self):
        self.order.refresh_from_db()
        self.tx.refresh_from_db()
        self.assertEqual(self.order.order_status, OrderStatus.CHECKOUT_PENDING)
        self.assertEqual(self.tx.status, PaymentStatus.PENDING)
        self.assertEqual(OrderStatusHistory.objects.filter(order=self.order).count(), 0)

    @patch("payments.razorpay.fetch_payment")
    def test_signed_and_captured_payment_confirms_order(self, fetch):
        fetch.return_value = self.provider_payment()
        response = self.post_return()
        self.order.refresh_from_db()
        self.tx.refresh_from_db()
        self.assertEqual(self.order.order_status, OrderStatus.CONFIRMED)
        self.assertEqual(self.order.payment_state, "captured")
        self.assertEqual(self.tx.status, PaymentStatus.SUCCESS)
        self.assertEqual(self.tx.external_transaction_id, "pay_real")
        self.assertIn(reverse("checkout:confirmation", kwargs={"order_id": self.order.pk}), response.url)
        self.assertNotIn("sessionid", response.cookies)

    @patch("payments.razorpay.fetch_payment")
    def test_signed_but_failed_payment_does_not_confirm_order(self, fetch):
        fetch.return_value = self.provider_payment("failed")
        response = self.post_return()
        self.order.refresh_from_db()
        self.tx.refresh_from_db()
        self.assertEqual(self.order.order_status, OrderStatus.CHECKOUT_PENDING)
        self.assertEqual(self.tx.status, PaymentStatus.FAILED)
        self.assertRedirects(response, reverse("checkout:checkout"), fetch_redirect_response=False)

    @patch("payments.razorpay.fetch_payment")
    def test_forged_signature_changes_nothing(self, fetch):
        response = self.post_return(signature="0" * 64, order_id=self.order.pk)
        self.assert_untouched()
        fetch.assert_not_called()
        self.assertRedirects(response, reverse("checkout:checkout"), fetch_redirect_response=False)

    @override_settings(RAZORPAY_KEY_SECRET="")
    def test_without_a_secret_nothing_is_accepted(self):
        self.post_return(signature="anything")
        self.assert_untouched()

    @patch("payments.razorpay.fetch_payment")
    def test_posted_order_id_cannot_redirect_a_payment_to_another_order(self, fetch):
        """Regression: a cheap order's genuine signature must never pay a different order."""
        cheap = Order.objects.create(
            order_number="#CHEAP", total_amount="10.00", currency=self.currency,
        )
        cheap_tx = PaymentTransaction.objects.create(
            order=cheap, gateway_key="razorpay_upi", amount="10.00", currency=self.currency,
            external_intent_id="order_cheap",
        )
        fetch.return_value = self.provider_payment(order_id="order_cheap", amount=1000)
        self.post_return(razorpay_order_id="order_cheap", order_id=self.order.pk)
        self.assert_untouched()
        cheap_tx.refresh_from_db()
        self.assertEqual(cheap_tx.status, PaymentStatus.SUCCESS)


class PlaceOrderCodAfterAbandonedOnlineAttemptTests(TestCase):
    """
    A customer who starts checkout with an online gateway (leaving an order
    stuck at CHECKOUT_PENDING when the payment is abandoned), then switches
    to Cash on Delivery and resubmits, must end up with a real PLACED_COD
    order — not one still stuck at CHECKOUT_PENDING, which the admin sees as
    an "abandoned checkout" instead of an order. The checkout form's hidden
    idempotency_key input isn't recomputed when the payment method changes,
    so the COD resubmission commonly arrives with the *same* idempotency_key
    as the earlier abandoned online attempt.
    """

    def setUp(self) -> None:
        self.currency, _ = Currency.objects.get_or_create(
            code="INR",
            defaults={"symbol": "₹", "exchange_rate_to_base": "1.00000000", "is_default": True},
        )
        self.profile = register_customer_email(
            email="cod-switch-test@example.com",
            password="testpass12345",
            name="Cod Switch Test",
        )
        category = Category.objects.create(name="Test Category", slug="test-category-cod")
        self.product = Product.objects.create(
            name="Test Yarn",
            slug="test-yarn-cod",
            sku="SKU-TEST-COD-1",
            category=category,
            base_price="500.00",
            mrp="500.00",
            purchase_price="300.00",
            stock_quantity=100,
        )
        self._courier_patch = patch("indiapost.tasks.create_indiapost_shipment_for_order.delay")
        self._courier_patch.start()
        self.addCleanup(self._courier_patch.stop)

        self.cart = Cart.objects.create(customer_profile=self.profile, currency=self.currency)
        CartItem.objects.create(
            cart=self.cart,
            product=self.product,
            quantity=1,
            unit_price_at_add=self.product.base_price,
        )
        self.session = create_checkout_session(cart=self.cart, customer_profile=self.profile)

    def test_cod_resubmission_with_stale_idempotency_key_converts_pending_order(self):
        idempotency_key = f"{self.session.pk}-stale-key-from-first-page-load"

        abandoned_order = place_order(
            checkout_session_id=self.session.pk,
            idempotency_key=idempotency_key,
            gateway_key="razorpay_upi",
            customer_profile=self.profile,
        )
        self.assertEqual(abandoned_order.order_status, OrderStatus.CHECKOUT_PENDING)

        self.session.refresh_from_db()

        cod_order = place_order(
            checkout_session_id=self.session.pk,
            idempotency_key=idempotency_key,
            gateway_key="cod",
            customer_profile=self.profile,
        )

        self.assertEqual(cod_order.pk, abandoned_order.pk)
        self.assertEqual(cod_order.order_status, OrderStatus.PLACED_COD)
        self.assertEqual(Order.objects.filter(cart=self.cart).count(), 1)

    def test_duplicate_cod_conversion_call_does_not_create_second_order(self):
        """
        Simulates a duplicate place_order call landing after the first one
        already converted an abandoned online order to COD, but before
        confirm_payment_success has flipped the session to COMPLETED (the
        window process_payment/confirm_payment_success runs in, outside
        place_order's transaction). The duplicate must return the same order,
        not fall through and create a second one with a second stock decrement.
        """
        idempotency_key_1 = f"{self.session.pk}-first-attempt-key"
        abandoned_order = place_order(
            checkout_session_id=self.session.pk,
            idempotency_key=idempotency_key_1,
            gateway_key="razorpay_upi",
            customer_profile=self.profile,
        )
        self.session.refresh_from_db()

        idempotency_key_2 = f"{self.session.pk}-cod-attempt-key"
        first_cod_call = place_order(
            checkout_session_id=self.session.pk,
            idempotency_key=idempotency_key_2,
            gateway_key="cod",
            customer_profile=self.profile,
        )
        self.assertEqual(first_cod_call.pk, abandoned_order.pk)
        self.assertEqual(first_cod_call.order_status, OrderStatus.PLACED_COD)

        #session.status is still DRAFT here — confirm_payment_success (which
        #flips it to COMPLETED) hasn't run yet, matching the real race window.
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, "draft")

        duplicate_call = place_order(
            checkout_session_id=self.session.pk,
            idempotency_key=idempotency_key_2,
            gateway_key="cod",
            customer_profile=self.profile,
        )

        self.assertEqual(duplicate_call.pk, abandoned_order.pk)
        self.assertEqual(Order.objects.filter(cart=self.cart).count(), 1)

        self.product.refresh_from_db()
        self.assertEqual(self.product.stock_quantity, 99)
