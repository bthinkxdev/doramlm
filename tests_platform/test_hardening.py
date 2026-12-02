"""Regression tests for the security, crash and compliance findings of the December 2026 audit."""

import logging
import re
import tempfile
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.contrib.sessions.models import Session
from django.core import mail
from django.core.cache import cache
from django.test import Client, RequestFactory, TestCase
from django.urls import URLPattern, URLResolver, get_resolver, reverse

from accounts.models import Subscription, Wishlist
from accounts.services import ensure_customer_profile_for_user, request_otp, verify_otp
from api.throttling import AnonThrottle, SensitiveThrottle, UserThrottle
from audit.models import AuditLog
from cart.models import Cart
from catalog.models import Review
from config.env import load_env_file
from core.redirects import safe_next
from core.services import get_site_settings
from marketing.models import Coupon, CouponRedemption
from marketing.services import validate_coupon_for_cart
from orders.models import Order, OrderStatus
from recurring.models import RecurringSchedule
from recurring.services import process_due_schedules
from tests_platform import factories as f


class Base(TestCase):
    def setUp(self):
        cache.clear()
        f.currency()


class RequestLimitTests(Base):
    def test_api_limits_cannot_be_reset_with_a_forged_address_header(self):
        for throttle in (AnonThrottle, UserThrottle, SensitiveThrottle):
            request = RequestFactory().get("/", REMOTE_ADDR="203.0.113.9", HTTP_X_FORWARDED_FOR="10.0.0.1, 10.0.0.2")
            self.assertEqual(throttle().get_ident(request), "203.0.113.9")

    def test_contact_form_is_limited_whatever_the_headers_say(self):
        url = reverse("core:submit-inquiry")
        for number in range(20):
            self.assertEqual(self.client.post(url, {}, HTTP_X_FORWARDED_FOR=f"10.0.0.{number}").status_code, 302)
        response = self.client.post(url, {}, HTTP_X_FORWARDED_FOR="10.9.9.9")
        self.assertEqual(response.status_code, 429)
        self.assertIn("Retry-After", response)

    def test_password_reset_cannot_flood_one_mailbox(self):
        f.User.objects.create_user("inbox@corp.test", "inbox@corp.test", f.PASSWORD)
        url = reverse("accounts:forgot-password")
        for _ in range(5):
            self.assertEqual(self.client.post(url, {"email": "inbox@corp.test"}).status_code, 302)
        self.assertEqual(self.client.post(url, {"email": "INBOX@corp.test "}).status_code, 429)
        self.assertEqual(len(mail.outbox), 5)

    def test_a_refused_coupon_leaves_the_cart_on_screen(self):
        self.client.post(reverse("cart:add"), {"product_id": f.product().pk, "quantity": 1})
        url = reverse("cart:coupon-apply")
        for _ in range(61):
            response = self.client.post(url, {"code": "NOPE"}, HTTP_HX_REQUEST="true")
        self.assertContains(response, "Too many requests")
        self.assertContains(response, 'id="cart-page-body"')

    def test_script_callers_are_refused_in_their_own_format(self):
        url = reverse("marketing:newsletter-subscribe")
        for _ in range(20):
            self.client.post(url, {"email": "bad"}, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        response = self.client.post(url, {"email": "bad"}, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual((response.status_code, response.json()["code"]), (429, "rate_limited"))


class EmailCodeTests(Base):
    def setUp(self):
        super().setUp()
        lookup = patch("accounts.forms.socket.getaddrinfo", return_value=[])
        lookup.start()
        self.addCleanup(lookup.stop)

    def resend(self, email):
        return self.client.post(reverse("accounts:resend-email-otp"), {"email": email}, HTTP_ACCEPT="application/json")

    def test_resend_needs_the_security_check_for_that_address_first(self):
        response = self.resend("stranger@gmail.com")
        self.assertEqual((response.status_code, response.json()["success"]), (403, False))
        self.assertEqual(len(mail.outbox), 0)

    def test_resend_works_after_the_check_and_answers_the_page_script(self):
        session = self.client.session
        session["otp_email"] = "shopper@gmail.com"
        session.save()
        response = self.resend("shopper@gmail.com")
        self.assertEqual((response.status_code, response.json()["success"]), (200, True))
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(self.resend("someone.else@gmail.com").status_code, 403)

    def test_passing_the_check_allows_a_resend(self):
        with patch("core.image_captcha.verify_answer"):
            self.client.post(reverse("accounts:login-email-otp"), {"email": "shopper@gmail.com"})
        self.assertEqual(self.client.session["otp_email"], "shopper@gmail.com")

    def test_the_page_sends_what_the_server_reads(self):
        page = self.client.get(reverse("accounts:verify-email-otp") + "?email=shopper@gmail.com")
        self.assertContains(page, "new URLSearchParams({ email:")
        self.assertContains(page, "6-digit")
        self.assertNotContains(page, "4-Digit")

    def test_phone_code_attempts_stop_at_the_limit(self):
        sent = []
        with patch("accounts.tasks.send_otp_sms.delay", side_effect=lambda **kw: sent.append(kw["otp_code"])):
            request_otp(phone="9876543210", purpose="login")
        wrong = "000000" if sent[0] != "000000" else "111111"
        for _ in range(settings.ACCOUNTS_OTP_MAX_ATTEMPTS):
            with self.assertRaises(Exception):
                verify_otp(phone="9876543210", otp_code=wrong, purpose="login")
        with self.assertRaisesMessage(Exception, "Maximum"):
            verify_otp(phone="9876543210", otp_code=sent[0], purpose="login")


class SignInTests(Base):
    def test_django_admin_sign_in_goes_through_the_limited_form(self):
        admin = f.superuser("boss")
        response = self.client.get("/admin/", follow=True)
        self.assertEqual(response.redirect_chain[-1][0], f"{reverse('dashboard:login')}?next=%2Fadmin%2F")
        posted = self.client.post("/admin/login/", {"username": "boss", "password": f.PASSWORD})
        self.assertEqual(posted.status_code, 302)
        self.assertNotIn("_auth_user_id", self.client.session)
        done = self.client.post(reverse("dashboard:login") + "?next=/admin/", {"email": "boss", "password": f.PASSWORD})
        self.assertRedirects(done, "/admin/", fetch_redirect_response=False)
        self.assertEqual(int(self.client.session["_auth_user_id"]), admin.pk)
        self.assertEqual(self.client.get("/admin/").status_code, 200)

    def test_a_non_staff_account_does_not_loop_at_the_admin(self):
        self.client.force_login(f.User.objects.create_user("shopper", password=f.PASSWORD))
        self.assertEqual(self.client.get("/admin/login/?next=/admin/").status_code, 403)

    def test_admin_sign_out_needs_a_form_post(self):
        self.client.force_login(f.superuser())
        self.assertEqual(self.client.get(reverse("dashboard:logout")).status_code, 405)
        self.assertIn("_auth_user_id", self.client.session)
        self.client.post(reverse("dashboard:logout"))
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_a_next_value_that_is_not_an_address_is_ignored(self):
        request = RequestFactory().get("/")
        for value in ("abc", "home", "//evil.example", "https://evil.example/x", "javascript:alert(1)"):
            self.assertEqual(safe_next(request, value, "/default/"), "/default/", value)
        self.assertEqual(safe_next(request, "/orders/?page=2", "/default/"), "/orders/?page=2")
        self.client.force_login(f.User.objects.create_user("shopper2", password=f.PASSWORD))
        for name in ("login", "login-email-otp", "verify-email-otp"):
            self.assertEqual(self.client.get(reverse(f"accounts:{name}") + "?next=abc").status_code, 302)

    def test_newsletter_never_redirects_to_another_site(self):
        response = self.client.post(
            reverse("marketing:newsletter-subscribe"), {"email": "a@corp.test"},
            HTTP_ACCEPT="text/html", HTTP_REFERER="https://evil.example/page",
        )
        self.assertEqual(response["Location"], reverse("cms:homepage") + "#newsletter")


class ContentSecurityTests(Base):
    def test_only_pinned_library_paths_are_trusted(self):
        policy = self.client.get(reverse("accounts:login"))["Content-Security-Policy"]
        scripts = next(part for part in policy.split(";") if part.strip().startswith("script-src"))
        for source in scripts.split():
            if "jsdelivr" in source or "cdnjs" in source:
                self.assertRegex(source, r"/\d+\.\d+\.\d+/$", "a whole code host must never be trusted")
        self.assertNotIn("https://cdn.jsdelivr.net ", scripts + " ")

    def test_every_public_library_tag_carries_an_integrity_hash(self):
        found = 0
        for template in Path(settings.BASE_DIR).rglob("*.html"):
            if ".venv" in template.parts:
                continue
            for tag in re.findall(r"<(?:script|link)\b[^>]*https://cdn(?:js\.cloudflare|\.jsdelivr)[^>]*>", template.read_text(encoding="utf-8")):
                found += 1
                self.assertIn('integrity="sha384-', tag, f"{template.name}: {tag[:90]}")
        self.assertGreaterEqual(found, 7)

    def test_partial_updates_only_run_scripts_the_server_vouched_for(self):
        source = (Path(settings.BASE_DIR) / "static/ui/js/partials.js").read_text(encoding="utf-8")
        self.assertIn("!== responseNonce) return;", source)

    def test_sales_export_cannot_start_a_spreadsheet_formula(self):
        item = f.product()
        order = f.paid_order(None, item)
        Order.objects.filter(pk=order.pk).update(
            delivery_address_snapshot={"name": '=HYPERLINK("https://evil.example","x")', "city": "@SUM(A1)"}
        )
        self.client.force_login(f.superuser())
        response = self.client.get(reverse("dashboard:reports-export"))
        body = b"".join(response.streaming_content).decode("utf-8-sig")
        self.assertIn("'=HYPERLINK", body)
        self.assertIn("'@SUM", body)
        self.assertTrue(AuditLog.objects.filter(action="report.sales_exported").exists())

    def test_django_admin_does_not_show_stored_secrets_and_can_remove_them(self):
        saved = get_site_settings()
        saved.razorpay_key_secret, saved.meta_capi_access_token = "old-secret-value", "meta-token-value"
        saved.save()
        self.client.force_login(f.superuser())
        page = self.client.get(f"/admin/core/sitesettings/{saved.pk}/change/")
        self.assertNotContains(page, "old-secret-value")
        self.assertNotContains(page, "meta-token-value")
        self.client.post("/admin/core/sitesettings/", {"action": "remove_stored_payment_keys", "_selected_action": [saved.pk]})
        saved.refresh_from_db()
        self.assertEqual((saved.razorpay_key_secret, saved.meta_capi_access_token), ("", "meta-token-value"))


class ReviewTests(Base):
    def setUp(self):
        super().setUp()
        self.root = f.root_member()
        self.buyer = f.register(self.root)
        self.item = f.product()
        self.url = reverse("catalog:submit-review", args=[self.item.pk])
        self.data = {"rating": 5, "title": "Good", "body": "Cleans well."}

    def test_only_a_delivered_purchase_can_be_reviewed_once(self):
        order = f.paid_order(self.buyer, self.item)
        self.client.force_login(self.buyer.user)
        self.client.post(self.url, self.data)
        self.assertFalse(Review.objects.exists(), "not delivered yet")
        Order.objects.filter(pk=order.pk).update(order_status=OrderStatus.DELIVERED)
        self.client.post(self.url, self.data)
        self.client.post(self.url, self.data)
        self.assertEqual(list(Review.objects.values_list("is_verified_purchase", flat=True)), [True])

    def test_someone_who_never_bought_it_is_refused(self):
        stranger = f.register(self.root)
        self.client.force_login(stranger.user)
        self.client.post(self.url, self.data)
        self.assertFalse(Review.objects.exists())


class CrashTests(Base):
    """Each of these requests used to end in a server error."""

    def setUp(self):
        super().setUp()
        self.admin = f.superuser()
        self.shopper = f.User.objects.create_user("shopper", password=f.PASSWORD)
        ensure_customer_profile_for_user(user=self.shopper)

    def test_account_and_api_requests_with_unexpected_shapes(self):
        self.client.force_login(self.shopper)
        for url in (reverse("accounts:address-list-create"), reverse("accounts:subscription-create")):
            self.assertLess(self.client.post(url, "[1,2]", content_type="application/json").status_code, 500)
        self.assertLess(self.client.post(reverse("accounts:subscription-create"), {"quantity": "x"}).status_code, 500)
        response = self.client.post(reverse("api:notifications-read"), "[1]", content_type="application/json")
        self.assertEqual(response.status_code, 400)

    def test_store_and_admin_requests_with_unexpected_values(self):
        item = f.product()
        price = self.client.get(reverse("catalog:variant-price", args=[item.pk]) + "?variant_id=abc&quantity=-4")
        self.assertEqual(price.status_code, 200)
        self.client.force_login(self.admin)
        ok = (200, 302)
        self.assertIn(self.client.post(reverse("dashboard:order-bulk-invoice"), {"order_ids": ["abc", "9" * 30]}).status_code, ok)
        self.assertIn(self.client.get(reverse("dashboard:product-list") + "?category=abc&status=abc").status_code, ok)
        self.assertEqual(self.client.get("/reports/admin/dashboard/").status_code, 200)
        huge = "9" * 25
        self.assertEqual(self.client.post(reverse("dashboard:token-policy"), {
            "token_value_rupees": huge, "max_share_percent": "10", "min_redemption_units": huge}).status_code, 302)
        self.assertEqual(self.client.post(reverse("dashboard:payout-settings"), {
            "minimum": huge, "maximum": huge, "max_open_requests": "1", "flat_fee": huge,
            "fee_percent": "0", "tax_percent": "0"}).status_code, 302)

    def test_invoice_buttons_have_the_script_that_runs_them(self):
        order = f.paid_order(None, f.product())
        self.client.force_login(self.admin)
        single = self.client.get(reverse("dashboard:order-invoice", args=[order.pk]))
        bulk = self.client.post(reverse("dashboard:order-bulk-invoice"), {"order_ids": [order.pk]})
        for page in (single, bulk):
            self.assertContains(page, 'data-call="downloadInvoice"')
            self.assertContains(page, "ui/js/actions.js")

    def test_the_nul_character_is_refused_before_it_reaches_the_database(self):
        for url in ("/shop/?q=%00", "/r/%00/", "/dashboard/login/?next=%00"):
            self.assertEqual(self.client.get(url).status_code, 400, url)
        self.assertEqual(self.client.post(reverse("cart:add"), {"product_id": "1\x00"}).status_code, 400)

    def test_saving_a_product_that_does_not_exist_is_not_found(self):
        for url in (reverse("cart:wishlist-toggle"), reverse("accounts:wishlist-add")):
            self.client.force_login(self.shopper)
            self.assertEqual(self.client.post(url, {"product_id": 999999}).status_code, 404, url)
        self.assertEqual(self.client.get(reverse("catalog:variant-price", args=[999999])).status_code, 404)

    def test_report_range_is_bounded(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse("dashboard:reports") + "?start=0001-01-01&end=9999-12-31")
        self.assertEqual(response.status_code, 200)
        self.assertLessEqual(len(response.context["sales_series"]["categories"]), 366)

    def test_tracking_number_is_checked(self):
        order = f.paid_order(None, f.product())
        self.client.force_login(self.admin)
        url = reverse("dashboard:order-tracking-update", args=[order.pk])
        self.assertEqual(self.client.post(url, {"waybill_number": "X" * 60}).status_code, 302)
        self.assertFalse(AuditLog.objects.filter(action="order.tracking_submitted").exists())

    def test_over_long_checkout_details_are_explained_not_crashed_on(self):
        item = f.product()
        self.client.post(reverse("cart:add"), {"product_id": item.pk, "quantity": 1})
        response = self.client.post(reverse("checkout:place-order"), {
            "gateway_key": "cod", "idempotency_key": "long-1", "guest_name": "N" * 400,
            "guest_email": "a@corp.test", "guest_phone": "9876543210", "guest_address_line1": "Street " * 80,
            "guest_address_line2": "Aluva H.O", "guest_city": "Kochi", "guest_state": "Kerala", "guest_pincode": "682001"})
        self.assertContains(response, "Use at most 150 characters.")
        self.assertFalse(Order.objects.exists())

    def test_a_number_typed_at_checkout_is_not_treated_as_verified(self):
        profile = ensure_customer_profile_for_user(user=self.shopper)
        profile.phone, profile.phone_verified = "9000000011", True
        profile.save()
        self.client.force_login(self.shopper)
        self.client.post(reverse("cart:add"), {"product_id": f.product().pk, "quantity": 1})
        self.client.post(reverse("checkout:place-order"), {
            "gateway_key": "cod", "idempotency_key": "phone-1", "guest_name": "Shopper Person",
            "guest_email": "a@corp.test", "guest_phone": "+91 98765 43210", "guest_address_line1": "Market Road",
            "guest_address_line2": "Aluva H.O", "guest_city": "Kochi", "guest_state": "Kerala", "guest_pincode": "682001"})
        profile.refresh_from_db()
        self.assertEqual((profile.phone, profile.phone_verified), ("9876543210", False))

    def test_a_cancelled_order_does_not_use_up_a_coupon(self):
        profile = ensure_customer_profile_for_user(user=self.shopper)
        coupon = Coupon.objects.create(code="ONCE", discount_value=Decimal("10"), max_uses=1, max_uses_per_customer=1)
        order = f.paid_order(None, f.product())
        CouponRedemption.objects.create(coupon=coupon, customer_profile=profile, order=order)
        Order.objects.filter(pk=order.pk).update(order_status=OrderStatus.CANCELLED)
        result = validate_coupon_for_cart(code="once", cart_subtotal=Decimal("500"), customer_profile_id=profile.pk)
        self.assertEqual(result["discount_amount"], Decimal("50.00"))

    def test_plan_settings_read_as_words(self):
        version = f.active_plan(self.admin, referral=[100])
        self.client.force_login(self.admin)
        page = self.client.get(reverse("dashboard:plan-version", args=[version.pk]))
        self.assertNotContains(page, "[&#x27;")
        self.assertContains(page, "Balanced")


class BrowsingTests(Base):
    def test_looking_around_writes_nothing_for_the_visitor(self):
        item = f.product()
        for url in (reverse("cms:homepage"), reverse("catalog:plp"), item.get_absolute_url(), reverse("cart:status"),
                    reverse("cart:wishlist-count"), reverse("accounts:login")):
            self.assertEqual(Client().get(url).status_code, 200, url)
        self.assertEqual((Cart.objects.count(), Wishlist.objects.count()), (0, 0))
        self.assertEqual(Session.objects.count(), 0)

    def test_an_expired_session_cookie_does_not_break_the_cart_or_wishlist(self):
        item = f.product()
        requests = (
            ("get", reverse("cart:page"), {}),
            ("post", reverse("cart:set"), {"product_id": item.pk, "quantity": 1}),
            ("post", reverse("cart:add"), {"product_id": item.pk, "quantity": 1, "buy_now": "true"}),
            ("post", reverse("cart:wishlist-toggle"), {"product_id": item.pk}),
            ("post", reverse("accounts:wishlist-remove"), {"product_id": item.pk}),
        )
        for method, url, data in requests:
            visitor = Client()
            visitor.cookies[settings.SESSION_COOKIE_NAME] = "expired0123456789expired0123456"
            response = getattr(visitor, method)(url, data)
            self.assertLess(response.status_code, 400, url)
        self.assertFalse(Cart.objects.filter(session_key__contains="expired").exists())

    def test_phone_search_is_a_form_that_opens_results(self):
        page = self.client.get(reverse("catalog:plp"))
        self.assertRegex(page.content.decode(), r'<form class="mobile-search__field" action="/shop/" method="get"')

    def test_disclosures_appear_once_filled_in(self):
        item = f.product()
        contact = reverse("core:contact-us")
        self.assertNotContains(self.client.get(contact), 'id="grievance"')
        self.assertNotContains(self.client.get(item.get_absolute_url()), "Product information")
        saved = get_site_settings()
        saved.legal_name, saved.grievance_officer_name = "Example Traders", "A Person"
        saved.grievance_officer_email = "grievance@corp.test"
        saved.save()
        item.country_of_origin, item.manufacturer_details = "India", "Example Works, Kochi"
        item.save()
        self.assertContains(self.client.get(contact), "grievance@corp.test")
        page = self.client.get(item.get_absolute_url())
        for text in ("Country of origin", "India", "Example Works, Kochi", "Example Traders"):
            self.assertContains(page, text)


class RouteSweepTests(Base):
    """Every address answers every kind of visitor without a server error or an access leak."""

    OPEN_TO_VISITORS = {"dashboard:login"}

    def routes(self, patterns=None, prefix="", namespace=""):
        for item in patterns or get_resolver().url_patterns:
            if isinstance(item, URLResolver):
                if str(item.pattern) == "admin/":
                    continue
                inner = f"{namespace}{item.namespace}:" if item.namespace else namespace
                yield from self.routes(item.url_patterns, prefix + str(item.pattern), inner)
            elif isinstance(item, URLPattern):
                route = prefix + str(item.pattern)
                path = re.sub(r"<int:\w+>", "1", re.sub(r"<(?:str|slug):\w+>|<(?!int:)\w+>", "x", route))
                if "^" not in path:
                    yield "/" + path, namespace + (item.name or "")

    def test_no_route_fails_and_admin_pages_refuse_outsiders(self):
        root = f.root_member()
        item = f.product()
        member = f.register(root)
        f.paid_order(member, item)
        shopper = f.User.objects.create_user("shopper", password=f.PASSWORD)
        ensure_customer_profile_for_user(user=shopper)
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        hostile = "?page=abc&next=abc&id=abc&q=%00&status=abc&category=abc&start=abc&depth=-1&quantity=abc"
        checked = 0
        for who in (None, shopper, member.user):
            for path, name in self.routes():
                if "logout" in path:
                    continue
                client = Client()
                if who is not None:
                    client.force_login(who)
                for method, url in (("get", path), ("get", path + hostile), ("post", path)):
                    cache.clear()
                    status = getattr(client, method)(url).status_code
                    checked += 1
                    # The India Post callback answers 503 while it has no token configured.
                    if not (status == 503 and path == "/indiapost/webhook/"):
                        self.assertLess(status, 500, f"{who} {method} {url}")
                    if name.startswith(("dashboard:", "reports:")) and name not in self.OPEN_TO_VISITORS:
                        self.assertIn(status, (302, 400, 403, 404, 405), f"{who} reached {url}")
        self.assertGreater(checked, 1500)


class RecurringTaskTests(Base):
    def test_a_schedule_without_its_subscription_does_not_stop_the_nightly_task(self):
        for object_id in (9001, 9002):
            RecurringSchedule.objects.create(
                content_type=ContentType.objects.get_for_model(Subscription), object_id=object_id,
                frequency="weekly", next_run_date=date(2026, 1, 1), status="active",
            )
        with self.assertLogs("recurring.services", level="ERROR") as captured:
            self.assertEqual(process_due_schedules(), [])
        self.assertEqual(len(captured.records), 2)
        self.assertEqual(set(RecurringSchedule.objects.values_list("next_run_date", flat=True)), {date(2026, 1, 1)})


class EnvironmentFileTests(TestCase):
    def load(self, text, **present):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / ".env"
            path.write_text(text, encoding="utf-8-sig")
            with patch("environ.Env.ENVIRON", dict(present)) as environment:
                load_env_file(path)
                return environment

    def test_indented_lines_are_read_and_existing_variables_win(self):
        loaded = self.load("    # comment\n    FIRST=one\n\texport SECOND=two  \n    KEPT=file\n", KEPT="shell")
        self.assertEqual((loaded["FIRST"], loaded["SECOND"], loaded["KEPT"]), ("one", "two", "shell"))

    def test_an_unreadable_line_is_reported_by_number_never_shown(self):
        with self.assertLogs("config.env", level="WARNING") as captured:
            self.load("GOOD=1\n    PASSWORD: hunter2-secret\n")
        self.assertIn("line 2", captured.output[0])
        self.assertNotIn("hunter2", "".join(captured.output))

    def test_a_missing_file_is_not_an_error(self):
        load_env_file(Path(settings.BASE_DIR) / "no-such-env-file")
