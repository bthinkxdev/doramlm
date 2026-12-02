"""An administrator can correct a member's details, with a reason, and every change is on the record."""

from __future__ import annotations

import io
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from audit import services as audit
from audit.models import AuditLog
from dashboard.permissions import ROLE_PERMISSIONS
from members import services
from members.models import Member
from tests_platform import factories as f

User = get_user_model()


def picture() -> SimpleUploadedFile:
    buffer = io.BytesIO()
    Image.new("RGB", (80, 80), "#3a7").save(buffer, "PNG")
    return SimpleUploadedFile("me.png", buffer.getvalue(), content_type="image/png")


def staff_in(group: str):
    Group.objects.get_or_create(name=group)
    user = User.objects.create_user(f"staff_{group.lower()}", password=f.PASSWORD, is_staff=True)
    user.groups.add(Group.objects.get(name=group))
    return user


class Base(TestCase):
    def setUp(self):
        self.root = f.root_member()
        self.member = f.register(self.root, activated=True)
        self.url = reverse("dashboard:member-action", args=[self.member.pk])
        self.back = reverse("dashboard:member-detail", args=[self.member.pk])
        self.client.force_login(self.root.user)

    def edit(self, **overrides):
        data = {
            "action": "profile",
            "full_name": "Corrected Name",
            "email": self.member.email,
            "mobile": self.member.mobile,
            "username": self.member.user.username,
            "reason": "Customer sent a corrected ID",
            **overrides,
        }
        return self.client.post(self.url, data)

    def messages(self, response):
        return [str(m) for m in self.client.get(response["Location"]).context["messages"]]


class ProfileEditTests(Base):
    def test_the_name_is_changed_everywhere_and_the_log_says_who_what_and_why(self):
        original = self.member.full_name
        response = self.edit()
        self.assertEqual(response.status_code, 302)
        self.member.refresh_from_db()
        self.assertEqual((self.member.full_name, self.member.user.first_name, self.member.user.last_name), ("Corrected Name", "Corrected", "Name"))
        entry = AuditLog.objects.get(action="member.profile_edited")
        self.assertEqual(
            (entry.actor_label, entry.entity_type, entry.entity_id, entry.reason, entry.before, entry.after),
            (self.root.user.username, "members.member", str(self.member.pk), "Customer sent a corrected ID",
             {"full_name": original}, {"full_name": "Corrected Name"}),
        )
        self.assertEqual(audit.verify_chain()["problems"], [])

    def test_only_what_changed_is_recorded(self):
        self.edit(mobile="9876543210", full_name=self.member.full_name)
        entry = AuditLog.objects.get(action="member.profile_edited")
        self.assertEqual(list(entry.after), ["mobile"] + (["mobile_verified"] if "mobile_verified" in entry.after else []))

    def test_a_reason_is_required(self):
        self.edit(reason="")
        self.member.refresh_from_db()
        self.assertNotEqual(self.member.full_name, "Corrected Name")
        self.assertFalse(AuditLog.objects.filter(action="member.profile_edited").exists())

    def test_nothing_changed_is_refused_and_not_logged(self):
        response = self.edit(full_name=self.member.full_name)
        self.assertIn("Nothing was changed.", self.messages(response))
        self.assertFalse(AuditLog.objects.filter(action="member.profile_edited").exists())

    def test_a_changed_email_or_mobile_must_be_verified_again(self):
        Member.objects.filter(pk=self.member.pk).update(email_verified_at=timezone.now(), mobile_verified_at=timezone.now())
        self.edit(email="new.address@mail.test", mobile="9123456780")
        self.member.refresh_from_db()
        self.assertEqual((self.member.email, self.member.user.email, self.member.mobile), ("new.address@mail.test", "new.address@mail.test", "9123456780"))
        self.assertIsNone(self.member.email_verified_at)
        self.assertIsNone(self.member.mobile_verified_at)
        entry = AuditLog.objects.get(action="member.profile_edited")
        self.assertEqual((entry.after["email_verified"], entry.after["mobile_verified"]), (False, False))

    def test_a_name_change_leaves_verification_alone(self):
        Member.objects.filter(pk=self.member.pk).update(email_verified_at=timezone.now())
        self.edit()
        self.member.refresh_from_db()
        self.assertIsNotNone(self.member.email_verified_at)

    def test_identity_that_belongs_to_someone_else_is_refused(self):
        other = f.register(self.root, activated=True)
        for field, value in (("email", other.email), ("mobile", other.mobile), ("username", other.user.username)):
            self.edit(**{field: value})
            self.member.refresh_from_db()
            self.assertNotEqual(getattr(self.member, field, None) if field != "username" else self.member.user.username, value, field)
        self.assertFalse(AuditLog.objects.filter(action="member.profile_edited").exists())

    def test_the_member_id_referral_code_and_place_cannot_be_changed_here(self):
        before = (self.member.member_id, self.member.referral_code, self.member.position.path, self.member.sponsor_node.sponsor_id)
        self.edit(member_id="DL9999999", referral_code="HACKED", parent_code=self.root.referral_code, side="R")
        self.member.refresh_from_db()
        after = (self.member.member_id, self.member.referral_code, self.member.position.path, self.member.sponsor_node.sponsor_id)
        self.assertEqual(before, after)

    def test_invalid_details_are_refused(self):
        for overrides in ({"email": "not-an-email"}, {"mobile": "123"}, {"username": "ab"}, {"full_name": "x"}):
            self.edit(**overrides)
        self.assertFalse(AuditLog.objects.filter(action="member.profile_edited").exists())

    def test_the_service_refuses_a_missing_reason_directly_too(self):
        with self.assertRaisesMessage(services.BusinessError, "A reason is required."):
            services.update_profile(self.member, full_name="Zed Zed", email=self.member.email, mobile=self.member.mobile,
                                    username=self.member.user.username, reason=" ", actor=self.root.user)


class PermissionTests(Base):
    def test_a_network_administrator_may_edit_but_a_support_agent_may_not(self):
        self.client.force_login(staff_in("SupportAgent"))
        self.assertEqual(self.edit().status_code, 403)
        self.assertTrue(AuditLog.objects.filter(action="security.permission_denied").exists())
        self.member.refresh_from_db()
        self.assertNotEqual(self.member.full_name, "Corrected Name")
        self.client.force_login(staff_in("NetworkAdmin"))
        self.assertEqual(self.edit().status_code, 302)
        self.member.refresh_from_db()
        self.assertEqual(self.member.full_name, "Corrected Name")

    def test_the_roles_carry_the_new_permissions(self):
        self.assertIn("members_edit", ROLE_PERMISSIONS["NetworkAdmin"])
        self.assertNotIn("members_edit", ROLE_PERMISSIONS["SupportAgent"])
        self.assertIn("audit_export", ROLE_PERMISSIONS["ComplianceOfficer"])
        self.assertNotIn("audit_export", ROLE_PERMISSIONS["NetworkAdmin"])
        self.assertTrue({"members_edit", "audit_export"} <= ROLE_PERMISSIONS["SuperAdmin"])

    def test_the_edit_forms_appear_only_for_those_who_may_use_them(self):
        html = self.client.get(self.back).content.decode()
        self.assertIn("Edit profile", html)
        self.assertIn("Change photo", html)
        self.client.force_login(staff_in("SupportAgent"))
        self.assertNotIn("Edit profile", self.client.get(self.back).content.decode())


class PhotoTests(Base):
    def test_a_photo_can_be_set_and_removed_with_a_reason_each_time(self):
        response = self.client.post(self.url, {"action": "photo", "photo": picture(), "reason": "Member emailed their photo"})
        self.assertEqual(response.status_code, 302)
        self.member.refresh_from_db()
        self.assertTrue(self.member.photo)
        changed = AuditLog.objects.get(action="member.photo_changed")
        self.assertEqual((changed.after, changed.reason), ({"has_photo": True}, "Member emailed their photo"))
        self.client.post(self.url, {"action": "photo_remove", "reason": "Not appropriate"})
        self.member.refresh_from_db()
        self.assertFalse(self.member.photo)
        self.assertEqual(AuditLog.objects.get(action="member.photo_removed").reason, "Not appropriate")

    def test_a_photo_without_a_reason_is_refused(self):
        self.client.post(self.url, {"action": "photo", "photo": picture(), "reason": ""})
        self.member.refresh_from_db()
        self.assertFalse(self.member.photo)

    def test_something_that_is_not_a_picture_is_refused(self):
        junk = SimpleUploadedFile("x.png", b"not an image", content_type="image/png")
        self.client.post(self.url, {"action": "photo", "photo": junk, "reason": "test"})
        self.member.refresh_from_db()
        self.assertFalse(self.member.photo)
        self.assertFalse(AuditLog.objects.filter(action="member.photo_changed").exists())


class HistoryAndAuditScreenTests(Base):
    def test_the_member_page_shows_who_changed_and_who_opened_the_record(self):
        self.edit()
        html = self.client.get(self.back).content.decode()
        self.assertIn("Change and access history", html)
        self.assertIn("member.profile_edited", html)
        self.assertIn("Customer sent a corrected ID", html)
        self.assertIn("data.viewed", html)  # the first visit above was itself recorded

    def test_the_history_is_hidden_from_roles_without_audit_access(self):
        self.client.force_login(staff_in("NetworkAdmin"))
        self.assertNotIn("Change and access history", self.client.get(self.back).content.decode())

    def test_the_audit_screen_filters_by_record_and_reports_the_chain(self):
        self.edit()
        other = f.register(self.root, activated=True)
        audit.record(action="test.elsewhere", entity=other)
        html = self.client.get(reverse("dashboard:audit-log"), {"record_type": "members.member", "record_id": str(self.member.pk)}).content.decode()
        self.assertIn("member.profile_edited", html)
        self.assertNotIn("test.elsewhere", html)
        self.assertIn("Intact", html)

    def test_a_broken_chain_is_flagged_on_the_screen(self):
        self.edit()
        with patch("dashboard.views.system.audit.verify_chain", return_value={"checked": 5, "problems": ["#3: the content no longer matches its hash"]}):
            html = self.client.get(reverse("dashboard:audit-log")).content.decode()
        self.assertIn("1 PROBLEM(S)", html)

    def test_exporting_needs_its_own_permission_and_is_itself_logged(self):
        with patch.dict(ROLE_PERMISSIONS, {"AuditReader": {"audit_view"}}):
            self.client.force_login(staff_in("AuditReader"))
            self.assertEqual(self.client.get(reverse("dashboard:audit-log"), {"export": "csv"}).status_code, 403)
            self.assertNotIn("Export CSV", self.client.get(reverse("dashboard:audit-log")).content.decode())
        self.client.force_login(self.root.user)
        response = self.client.get(reverse("dashboard:audit-log"), {"export": "csv", "action": "member."})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(AuditLog.objects.filter(action="report.audit_exported", reason__contains="action=member.").exists())
