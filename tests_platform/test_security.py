"""Regression tests for the vulnerabilities found in the original application, and new controls."""

import re
from unittest.mock import patch

from django.conf import settings
from django.core import mail
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from accounts import security
from accounts.exceptions import OTPVerificationError
from accounts.models import EmailOTPRequest, LoginEvent
from accounts.services import (
    login_or_create_customer_by_email,
    register_customer_email,
    request_email_otp,
    verify_email_otp,
)
from audit.models import AuditLog
from cart.models import CartItem
from core.exceptions import BusinessError
from core.csv_export import safe_cell
from orders.models import Order
from tests_platform import factories as f

EMAIL = "someone@gmail.com"


def otp_from_outbox():
    return re.search(r"code is: (\d+)", mail.outbox[-1].body).group(1)


class AccountTakeoverTests(TestCase):
    def setUp(self):
        # Email addresses are checked with a DNS lookup; answer it here instead of on the network.
        lookup = patch("accounts.forms.socket.getaddrinfo", return_value=[])
        lookup.start()
        self.addCleanup(lookup.stop)
        cache.clear()
        self.root = f.root_member()

    def test_guest_checkout_cannot_touch_an_existing_account(self):
        victim = register_customer_email(email=EMAIL, password=f.PASSWORD, name="Real Owner")
        victim.phone = "9876500000"
        victim.save()
        item = f.product()
        self.client.post(reverse("cart:add"), {"product_id": item.pk, "quantity": 1})
        response = self.client.post(
            reverse("checkout:place-order"),
            {"gateway_key": "cod", "idempotency_key": "attack-1", "guest_name": "Attacker Person", "guest_email": EMAIL,
             "guest_phone": "9123456789", "guest_address_line1": "Some Street", "guest_address_line2": "Aluva H.O", "guest_city": "Kochi",
             "guest_state": "Kerala", "guest_pincode": "682001"},
        )
        self.assertEqual(response.status_code, 302)
        victim.refresh_from_db()
        victim.user.refresh_from_db()
        self.assertEqual((victim.phone, victim.user.first_name), ("9876500000", "Real"))
        self.assertFalse(victim.addresses.exists())
        order = Order.objects.get(idempotency_key="attack-1")
        self.assertIsNone(order.customer_profile)
        self.assertEqual(order.delivery_address_snapshot["email"], EMAIL)
        return order

    def test_order_pages_are_private(self):
        order = self.test_guest_checkout_cannot_touch_an_existing_account()
        urls = [
            reverse("checkout:confirmation", args=[order.pk]),
            reverse("checkout:razorpay-pay", args=[order.pk]),
            reverse("accounts:customer-invoice", args=[order.pk]),
        ]
        self.assertEqual(self.client.get(urls[0]).status_code, 200)  # the placing browser
        stranger = Client()
        for url in urls:
            self.assertEqual(stranger.get(url).status_code, 404, url)
        stranger.force_login(f.register(self.root).user)
        for url in urls:
            self.assertEqual(stranger.get(url).status_code, 404, url)

    def test_registration_cannot_claim_a_passwordless_account(self):
        profile = login_or_create_customer_by_email(email=EMAIL)
        with self.assertRaises(ValueError):
            register_customer_email(email=EMAIL, password=f.PASSWORD, name="Attacker")
        profile.user.refresh_from_db()
        self.assertFalse(profile.user.has_usable_password())

    def test_emailed_codes_never_open_staff_or_member_accounts(self):
        member = f.register(self.root, email="member.person@gmail.com")
        for user in (self.root.user, member.user):
            type(user).objects.filter(pk=user.pk).update(email=f"p{user.pk}@gmail.com")
            email = f"p{user.pk}@gmail.com"
            self.assertIsNone(request_email_otp(email=email, purpose="login"))
            self.assertNotRegex(mail.outbox[-1].body, r"\d{4,}")
            with self.assertRaises(BusinessError):
                login_or_create_customer_by_email(email=email)
        self.assertFalse(EmailOTPRequest.objects.exists())

    def test_code_is_six_digits_hashed_and_attempt_limited(self):
        request_email_otp(email=EMAIL, purpose="login")
        code = otp_from_outbox()
        self.assertEqual(len(code), 6)
        stored = EmailOTPRequest.objects.get()
        self.assertNotIn(code, stored.otp_hash)
        wrong = "000000" if code != "000000" else "111111"
        for _ in range(settings.ACCOUNTS_OTP_MAX_ATTEMPTS):
            with self.assertRaises(OTPVerificationError):
                verify_email_otp(email=EMAIL, otp_code=wrong, purpose="login")
        with self.assertRaisesMessage(OTPVerificationError, "Maximum"):
            verify_email_otp(email=EMAIL, otp_code=code, purpose="login")

    def test_a_new_code_invalidates_the_old_one_and_works_once(self):
        request_email_otp(email=EMAIL, purpose="login")
        old = otp_from_outbox()
        request_email_otp(email=EMAIL, purpose="login")
        new = otp_from_outbox()
        if old != new:
            with self.assertRaises(OTPVerificationError):
                verify_email_otp(email=EMAIL, otp_code=old, purpose="login")
        verify_email_otp(email=EMAIL, otp_code=new, purpose="login")
        with self.assertRaises(OTPVerificationError):
            verify_email_otp(email=EMAIL, otp_code=new, purpose="login")

    def test_codes_are_not_logged(self):
        with self.assertLogs("notifications.services", level="INFO") as logs:
            request_email_otp(email=EMAIL, purpose="login")
        self.assertNotIn(otp_from_outbox(), " ".join(logs.output))

    @override_settings(PHONE_OTP_ENABLED=False)
    def test_phone_codes_are_off_without_a_provider(self):
        self.assertEqual(self.client.post(reverse("accounts:otp-request"), {}).status_code, 404)


class SignInTests(TestCase):
    def setUp(self):
        cache.clear()
        self.admin = f.superuser("boss")

    def sign_in(self, password=f.PASSWORD, **extra):
        return self.client.post(reverse("accounts:login"), {"identifier": "boss", "password": password, **extra})

    def test_repeated_failures_are_blocked_and_recorded_without_passwords(self):
        for _ in range(settings.LOGIN_FAILURE_LIMIT):
            self.assertEqual(self.sign_in("wrong-password-1").status_code, 401)
        self.assertContains(self.sign_in(), "Too many failed attempts", status_code=401)
        self.assertEqual(LoginEvent.objects.filter(success=False).count(), settings.LOGIN_FAILURE_LIMIT)
        self.assertNotIn("wrong-password-1", str(list(LoginEvent.objects.values())))

    def test_next_cannot_leave_the_site(self):
        response = self.sign_in(next="https://evil.example/phish")
        self.assertNotIn("evil.example", response.url)
        self.client.logout()
        response = self.client.post(
            reverse("dashboard:login"), {"email": "boss", "password": f.PASSWORD, "next": "//evil.example"}
        )
        self.assertNotIn("evil.example", response.url)

    def test_revoked_session_stops_working(self):
        self.sign_in()
        other = Client()
        other.post(reverse("accounts:login"), {"identifier": "boss", "password": f.PASSWORD})
        self.assertEqual(other.get(reverse("accounts:sessions")).status_code, 200)
        self.client.post(reverse("accounts:session-revoke"))
        self.assertEqual(other.get(reverse("accounts:sessions")).status_code, 302)
        self.assertEqual(self.client.get(reverse("accounts:sessions")).status_code, 200)

    def test_a_password_alone_signs_staff_in(self):
        response = self.sign_in()
        self.assertRedirects(response, "/dashboard/", fetch_redirect_response=False)
        for url in (reverse("dashboard:home"), reverse("dashboard:wallets"), "/api/v1/admin/members/"):
            self.assertEqual(self.client.get(url).status_code, 200, url)
        self.assertEqual(self.client.get("/accounts/mfa/").status_code, 404)

    def test_headers(self):
        response = self.client.get(reverse("accounts:login"))
        self.assertIn("frame-ancestors 'none'", response["Content-Security-Policy"])
        self.assertEqual(response["X-Frame-Options"], "DENY")
        self.assertIn("no-", response["Cache-Control"])
        self.assertRegex(response["X-Request-ID"], r"^[0-9a-f]{32}$")


class ApiTests(TestCase):
    def setUp(self):
        cache.clear()
        self.root = f.root_member()
        self.left = f.register(self.root, preference="left")
        self.right = f.register(self.root, preference="right")

    def get(self, name, *args, **params):
        return self.client.get(reverse(f"api:{name}", args=args), params)

    def test_requires_authentication_and_membership(self):
        self.assertIn(self.get("cash-wallet").status_code, (401, 403))
        self.client.force_login(f.User.objects.create_user("shopper", password=f.PASSWORD))
        self.assertEqual(self.get("cash-wallet").status_code, 403)

    def test_members_cannot_see_outside_their_team_or_any_contact_details(self):
        self.client.force_login(self.left.user)
        for target in (self.right.member_id, self.root.member_id, "DL9999999"):
            response = self.get("binary-tree", member=target)
            self.assertEqual(response.status_code, 404)
        self.client.force_login(self.root.user)
        body = (
            self.get("binary-tree").content + self.get("referrals").content
            + self.get("binary-descendants").content + self.get("sponsor-genealogy").content
        ).decode()
        for member in (self.left, self.right):
            self.assertIn(member.member_id, body)
            self.assertNotIn(member.email, body)
            self.assertNotIn(member.mobile, body)

    def test_one_members_records_are_invisible_to_another(self):
        from support.services import open_ticket

        ticket = open_ticket(self.left.user, subject="Private", category="other", body="secret text")
        order = f.paid_order(self.left, f.product())
        self.client.force_login(self.right.user)
        self.assertEqual(self.get("ticket", ticket.pk).status_code, 404)
        self.assertEqual(self.get("order", order.pk).status_code, 404)
        self.assertEqual(self.client.post(reverse("api:payout-cancel", args=[1])).status_code, 404)
        for name in ("admin-members", "admin-binary-tree", "admin-audit", "admin-summary"):
            self.assertEqual(self.get(name).status_code, 403, name)

    def test_product_api_never_exposes_cost(self):
        f.product()
        body = self.get("products").json()
        self.assertNotIn("purchase", str(body).lower())

    def test_registration_needs_csrf_and_reports_field_errors(self):
        strict = Client(enforce_csrf_checks=True)
        data = {"sponsor_code": self.root.referral_code, "full_name": "New Person", "mobile": "9812312312",
                "email": "new@mail.test", "username": "newperson", "password": f.PASSWORD, "accept_agreement": True}
        self.assertEqual(strict.post(reverse("api:register"), data).status_code, 403)
        bad = self.client.post(reverse("api:register"), {**data, "mobile": "123", "sponsor_code": "NOPE"})
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(set(bad.json()["error"]["fields"]), {"mobile", "sponsor_code"})
        created = self.client.post(reverse("api:register"), data)
        self.assertEqual(created.status_code, 201, created.content)
        self.assertEqual(self.get("member").json()["member_id"], created.json()["member_id"])

    def test_session_writes_require_csrf(self):
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.left.user)
        response = strict.post(reverse("api:tickets"), {"subject": "Hello", "category": "other", "body": "Text"})
        self.assertEqual(response.status_code, 403)

    def test_referral_link_is_remembered_for_checkout(self):
        self.client.get(reverse("referral", args=[self.left.referral_code]))
        self.assertEqual(self.client.session["referral_code"], self.left.referral_code)


class SafetyTests(TestCase):
    def test_spreadsheet_formulas_are_neutralised(self):
        self.assertEqual(safe_cell("=HYPERLINK(1)"), "'=HYPERLINK(1)")
        self.assertEqual(safe_cell(-5), -5)

    def test_audit_entries_are_permanent_and_redacted(self):
        from django.db import DatabaseError, transaction

        from audit import services

        entry = services.record(action="test", after={"password": "hunter2", "note": "fine"})
        self.assertEqual(entry.after, {"password": "[redacted]", "note": "fine"})
        with self.assertRaises(DatabaseError), transaction.atomic():
            AuditLog.objects.filter(pk=entry.pk).delete()

    def test_private_uploads_check_content_not_name(self):
        from django.core.exceptions import ValidationError
        from django.core.files.uploadedfile import SimpleUploadedFile

        from core.uploads import validate_document

        with self.assertRaises(ValidationError):
            validate_document(SimpleUploadedFile("scan.pdf", b"<script>alert(1)</script>"))
        self.assertEqual(validate_document(SimpleUploadedFile("anything.txt", b"\x89PNG\r\n\x1a\nxx")), "png")

    def test_non_numeric_parameters_do_not_crash_pages(self):
        f.currency()
        for query in ("category=shirts", "subcategory=x&category=y", "brand=%27", "min_price=abc", "page=-1", "page=zz"):
            with self.subTest(query=query):
                self.assertEqual(self.client.get(f"{reverse('catalog:plp')}?{query}").status_code, 200)
        self.assertEqual(self.client.post(reverse("accounts:wishlist-remove"), {"product_id": "x"}).status_code, 302)

    def test_every_third_party_fetch_is_allowed_by_the_policy(self):
        allowed = self.client.get(reverse("accounts:login"))["Content-Security-Policy"]
        connect = next(part for part in allowed.split(";") if part.strip().startswith("connect-src"))
        hosts = set()
        for path in (settings.BASE_DIR / "templates").rglob("*.html"):
            hosts.update(re.findall(r"""fetch\(\s*['"](https://[^/'"]+)""", path.read_text(encoding="utf-8")))
        self.assertIn("https://api.postalpincode.in", hosts)
        for host in hosts:
            self.assertIn(host, connect)

    def test_admin_tables_show_local_time_and_words(self):
        from datetime import datetime, timezone

        from dashboard.ops import cell

        self.assertEqual(cell(datetime(2026, 11, 30, 20, 0, tzinfo=timezone.utc)).text, "1 Dec 2026, 01:30")
        self.assertEqual((cell(True).text, cell(False).text, cell(0).text, cell(None).text), ("Yes", "No", 0, "—"))

    def test_a_broker_outage_never_breaks_the_operation_that_queued_work(self):
        from unittest.mock import MagicMock

        from core.queueing import enqueue_after_commit

        task = MagicMock()
        task.name = "notify"
        task.delay.side_effect = ConnectionError("broker down")
        with self.assertLogs("core.queueing", "ERROR"), self.captureOnCommitCallbacks(execute=True):
            enqueue_after_commit(task, order_id=1)
            task.delay.assert_not_called()  # only after the business change is committed
        task.delay.assert_called_once_with(order_id=1)

    def test_rate_limits_use_the_strict_cache(self):
        from api.throttling import AnonThrottle, SensitiveThrottle, UserThrottle
        from config.settings.base import CACHES
        from core.caching import guard_cache

        self.assertTrue(CACHES["default"]["OPTIONS"]["IGNORE_EXCEPTIONS"])
        self.assertNotIn("IGNORE_EXCEPTIONS", CACHES["guard"]["OPTIONS"])
        for throttle in (AnonThrottle, UserThrottle, SensitiveThrottle):
            self.assertIs(throttle.cache, guard_cache)
        self.assertIs(security.cache, guard_cache)
        self.assertTrue(settings.CELERY_TASK_IGNORE_RESULT)

    def test_catalogue_changes_are_audited(self):
        from catalog.models import Category

        self.client.force_login(f.superuser())
        created = self.client.post(reverse("dashboard:category-create"), {"name": "Audited", "slug": "audited", "display_order": "0", "is_active": "on"})
        category = Category.objects.get(slug="audited")
        entry = AuditLog.objects.get(action="store.category_created")
        self.assertEqual((created.status_code, entry.entity_id, entry.after["name"]), (302, str(category.pk), "Audited"))
        self.client.post(reverse("dashboard:category-update", args=[category.pk]), {"name": "Renamed", "slug": "audited", "display_order": "0", "is_active": "on", "reason": "Fix the spelling"})
        changed = AuditLog.objects.get(action="store.category_updated")
        self.assertEqual((changed.before["name"], changed.after["name"], changed.reason), ("Audited", "Renamed", "Fix the spelling"))
        self.client.post(reverse("dashboard:category-delete", args=[category.pk]), {"reason": "No longer sold"})
        deleted = AuditLog.objects.get(action="store.category_deleted")
        self.assertEqual((deleted.before["name"], deleted.reason), ("Renamed", "No longer sold"))

    def test_every_scheduled_task_exists(self):
        from config.celery import app

        app.loader.import_default_modules()
        missing = sorted({entry["task"] for entry in settings.CELERY_BEAT_SCHEDULE.values()} - set(app.tasks))
        self.assertEqual(missing, [])

    def test_readiness_reports_a_broken_dependency_without_details(self):
        from unittest.mock import patch

        from core.tasks import celery_health_check

        cache.clear()
        ready = self.client.get("/health/ready/")
        self.assertEqual((ready.status_code, ready.json()["status"]), (200, "ok"))
        self.assertEqual(ready.json()["checks"]["background_worker"], "not_seen")
        celery_health_check()
        self.assertEqual(self.client.get("/health/ready/").json()["checks"]["background_worker"], "ok")
        with patch("core.views.guard_cache.set", side_effect=ConnectionError("redis at 10.0.0.5 refused")), self.assertLogs("core.views", "ERROR"):
            broken = self.client.get("/health/ready/")
        self.assertEqual(broken.status_code, 503)
        self.assertEqual(broken.json()["checks"], {"database": "ok", "cache": "failed"})
        self.assertNotIn("10.0.0.5", broken.content.decode())

    def test_negative_cart_quantity_is_refused(self):
        item = f.product()
        f.currency()
        self.client.post(reverse("cart:add"), {"product_id": item.pk, "quantity": -3})
        self.assertFalse(CartItem.objects.exists())

    def test_production_settings_refuse_unsafe_configuration(self):
        import os
        import subprocess
        import sys

        env = {**os.environ, "DJANGO_SETTINGS_MODULE": "config.settings.prod", "SECRET_KEY": "short", "FIELD_ENCRYPTION_KEYS": ""}
        result = subprocess.run([sys.executable, "-c", "import django; django.setup()"], env=env, capture_output=True, text=True, cwd=settings.BASE_DIR)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("SECRET_KEY", result.stderr)
