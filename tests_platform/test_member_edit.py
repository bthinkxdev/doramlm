"""An administrator can correct a member's details, with a reason, and every change is on the record."""

from __future__ import annotations

import io
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from audit import services as audit
from audit.models import AuditLog
from compensation.models import Commission
from core.services import get_site_settings
from dashboard.permissions import ROLE_PERMISSIONS
from members import services
from members.models import Member, MemberStatusHistory
from network import selectors as network_selectors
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
        self.edit(member_id="DL9999999", referral_code="HACKED", parent_code=self.root.referral_code, side="R", sponsor_code=self.root.member_id)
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


@override_settings(COMPENSATION_UNLOCKED_FOR_TESTING=True)
class IdentifierTests(Base):
    def change(self, **overrides):
        data = {"action": "identifiers", "member_id": self.member.member_id, "referral_code": self.member.referral_code,
                "reason": "Demo needs a readable ID", **overrides}
        return self.client.post(self.url, data)

    def test_the_id_and_code_change_and_every_trace_is_kept(self):
        old_id, old_code = self.member.member_id, self.member.referral_code
        self.assertEqual(self.change(member_id="demo0001", referral_code="demo1x").status_code, 302)
        self.member.refresh_from_db()
        self.assertEqual((self.member.member_id, self.member.referral_code), ("DEMO0001", "DEMO1X"))
        entry = AuditLog.objects.get(action="member.identifiers_changed")
        self.assertEqual(
            (entry.actor_label, entry.entity_id, entry.reason, entry.before, entry.after),
            (self.root.user.username, str(self.member.pk), "Demo needs a readable ID",
             {"member_id": old_id, "referral_code": old_code}, {"member_id": "DEMO0001", "referral_code": "DEMO1X"}),
        )
        history = {h.field: (h.from_value, h.to_value, h.reason) for h in MemberStatusHistory.objects.filter(member=self.member, field__in=["member_id", "referral_code"])}
        self.assertEqual(history["member_id"], (old_id, "DEMO0001", "Demo needs a readable ID"))
        self.assertEqual(history["referral_code"][0], old_code)
        self.assertEqual(audit.verify_chain()["problems"], [])
        self.assertEqual(services.find_by_code("demo0001"), self.member)
        self.assertIsNone(services.find_by_code(old_code))

    def test_only_what_changed_is_recorded(self):
        self.change(member_id="DEMO0002")
        entry = AuditLog.objects.get(action="member.identifiers_changed")
        self.assertEqual((list(entry.before), list(entry.after)), (["member_id"], ["member_id"]))

    def test_a_reason_a_real_change_and_a_valid_value_are_required(self):
        before = (self.member.member_id, self.member.referral_code)
        for overrides in ({"reason": " ", "member_id": "DEMO0003"}, {}, {"member_id": "ab"}, {"referral_code": "has space"}, {"member_id": "WAY-TOO-LONG-ID-12345"}):
            self.change(**overrides)
        self.member.refresh_from_db()
        self.assertEqual((self.member.member_id, self.member.referral_code), before)
        self.assertFalse(AuditLog.objects.filter(action="member.identifiers_changed").exists())

    def test_a_value_another_member_uses_is_refused_whether_it_is_an_id_or_a_code(self):
        other = f.register(self.root, activated=True)
        for overrides in ({"member_id": other.member_id}, {"member_id": other.referral_code},
                          {"referral_code": other.referral_code}, {"referral_code": other.member_id}):
            self.change(**overrides)
        self.member.refresh_from_db()
        self.assertNotIn(self.member.member_id, (other.member_id, other.referral_code))
        self.assertNotIn(self.member.referral_code, (other.member_id, other.referral_code))
        self.assertFalse(AuditLog.objects.filter(action="member.identifiers_changed").exists())

    def test_a_number_given_by_hand_is_skipped_when_new_ids_are_issued(self):
        prefix = get_site_settings().member_id_prefix
        Member.objects.filter(pk=self.member.pk).update(member_id=f"{prefix}0000777")
        with patch("members.services.next_sequence_value", side_effect=[777, 778]):
            self.assertEqual(services.next_member_id(), f"{prefix}0000778")

    def test_it_is_refused_on_a_site_where_the_plan_is_locked(self):
        before = self.member.member_id
        with override_settings(COMPENSATION_UNLOCKED_FOR_TESTING=False):
            self.change(member_id="DEMO0004")
            self.assertNotIn("Change member ID and referral code", self.client.get(self.back).content.decode())
            with self.assertRaisesMessage(services.BusinessError, "development or demonstration site"):
                services.change_identifiers(self.member, member_id="DEMO0004", referral_code=self.member.referral_code, reason="x", actor=self.root.user)
        self.member.refresh_from_db()
        self.assertEqual(self.member.member_id, before)

    def test_the_form_is_offered_only_to_those_who_may_use_it_and_a_support_agent_is_refused(self):
        self.assertIn("Change member ID and referral code", self.client.get(self.back).content.decode())
        self.client.force_login(staff_in("SupportAgent"))
        self.assertNotIn("Change member ID and referral code", self.client.get(self.back).content.decode())
        self.assertEqual(self.change(member_id="DEMO0005").status_code, 403)
        self.member.refresh_from_db()
        self.assertNotEqual(self.member.member_id, "DEMO0005")


@override_settings(COMPENSATION_UNLOCKED_FOR_TESTING=True)
class SponsorChangeTests(Base):
    def setUp(self):
        super().setUp()
        self.b = f.register(self.member, activated=True)  # root > member > b > c
        self.c = f.register(self.b, activated=True)
        self.d = f.register(self.root, activated=True)  # root > d

    def change(self, who, to, reason="Joined through a different person"):
        return self.client.post(reverse("dashboard:member-action", args=[who.pk]), {"action": "sponsor", "sponsor_code": to.member_id, "reason": reason})

    def node(self, member):
        member.sponsor_node.refresh_from_db()
        return member.sponsor_node

    def test_the_member_and_their_whole_team_move_and_the_binary_tree_stays(self):
        placement = {m.pk: (m.position.path, m.position.parent_id) for m in (self.b, self.c)}
        self.assertEqual(self.change(self.b, self.d).status_code, 302)
        b, c, d = self.node(self.b), self.node(self.c), self.node(self.d)
        self.assertEqual((b.sponsor_id, b.path, b.depth), (self.d.pk, f"{d.path}{self.b.pk}/", d.depth + 1))
        self.assertEqual((c.sponsor_id, c.path, c.depth), (self.b.pk, f"{b.path}{self.c.pk}/", b.depth + 1))
        self.assertEqual([n.member_id for n in network_selectors.sponsor_team(self.d, level=2)], [self.c.pk])
        self.assertEqual(list(network_selectors.sponsor_team(self.member)), [])
        for m in (self.b, self.c):
            m.position.refresh_from_db()
            self.assertEqual((m.position.path, m.position.parent_id), placement[m.pk])

    def test_who_what_and_why_are_logged_and_shown_on_the_member_page(self):
        self.change(self.b, self.d)
        entry = AuditLog.objects.get(action="member.sponsor_changed")
        self.assertEqual(
            (entry.actor_label, entry.entity_id, entry.reason, entry.before["referred_by"], entry.after["referred_by"], entry.after["moved"]),
            (self.root.user.username, str(self.b.pk), "Joined through a different person", self.member.member_id, self.d.member_id, 2),
        )
        history = MemberStatusHistory.objects.get(member=self.b, field="sponsor")
        self.assertEqual((history.from_value, history.to_value, history.changed_by), (self.member.member_id, self.d.member_id, self.root.user))
        self.assertEqual(audit.verify_chain()["problems"], [])
        self.assertIn("member.sponsor_changed", self.client.get(reverse("dashboard:member-detail", args=[self.b.pk])).content.decode())

    def test_a_cycle_oneself_the_same_sponsor_and_the_first_member_are_refused(self):
        for who, to in ((self.member, self.c), (self.b, self.b), (self.b, self.member), (self.root, self.d)):
            self.change(who, to)
        self.assertEqual([self.node(m).sponsor_id for m in (self.member, self.b, self.root)], [self.root.pk, self.member.pk, None])
        self.assertFalse(AuditLog.objects.filter(action="member.sponsor_changed").exists())

    def test_a_reason_a_known_active_sponsor_and_the_unlock_are_required(self):
        self.change(self.b, self.d, reason=" ")
        self.change(self.b, SimpleNamespace(member_id="NOSUCHID"))
        Member.objects.filter(pk=self.d.pk).update(status="suspended")
        self.change(self.b, self.d)
        Member.objects.filter(pk=self.d.pk).update(status="active")
        with override_settings(COMPENSATION_UNLOCKED_FOR_TESTING=False):
            self.change(self.b, self.d)
            self.assertNotIn("Change who referred this member", self.client.get(reverse("dashboard:member-detail", args=[self.b.pk])).content.decode())
        self.assertEqual(self.node(self.b).sponsor_id, self.member.pk)
        self.assertFalse(AuditLog.objects.filter(action="member.sponsor_changed").exists())

    def test_income_already_paid_is_left_exactly_as_it_was(self):
        before = list(Commission.objects.order_by("pk").values_list("pk", "beneficiary_id", "amount_paise", "status"))
        self.change(self.b, self.d)
        self.assertEqual(list(Commission.objects.order_by("pk").values_list("pk", "beneficiary_id", "amount_paise", "status")), before)

    def test_only_those_with_network_permission_may_do_it(self):
        self.client.force_login(staff_in("SupportAgent"))
        self.assertEqual(self.change(self.b, self.d).status_code, 403)
        self.assertEqual(self.node(self.b).sponsor_id, self.member.pk)
        self.client.force_login(staff_in("NetworkAdmin"))
        self.assertEqual(self.change(self.b, self.d).status_code, 302)
        self.assertEqual(self.node(self.b).sponsor_id, self.d.pk)
