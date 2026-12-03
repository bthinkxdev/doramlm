"""Member profile photos, and the demonstration seeder that must never touch real data."""

from __future__ import annotations

import io
import shutil
import tempfile
from datetime import timedelta

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from compensation.models import PlanVersion
from core.exceptions import BusinessError
from events.models import OutboxEvent, OutboxStatus
from members.models import Member
from network import selectors
from tests_platform import factories as f


def picture(size=(300, 200), fmt="PNG", name="me.png") -> SimpleUploadedFile:
    buffer = io.BytesIO()
    Image.new("RGB", size, "#3a7bd5").save(buffer, fmt)
    return SimpleUploadedFile(name, buffer.getvalue(), content_type="image/png")


class TemporaryMedia(TestCase):
    """Uploaded pictures go to a throw-away folder, never the real media directory."""

    def setUp(self):
        self.media = tempfile.mkdtemp(prefix="dora-test-media-")
        self.private = tempfile.mkdtemp(prefix="dora-test-private-")
        override = override_settings(MEDIA_ROOT=self.media, PRIVATE_MEDIA_ROOT=self.private)
        override.enable()
        self.addCleanup(override.disable)
        self.addCleanup(shutil.rmtree, self.media, True)
        self.addCleanup(shutil.rmtree, self.private, True)


class PhotoTests(TemporaryMedia):
    def setUp(self):
        super().setUp()
        self.root = f.root_member()
        self.member = f.register(self.root, activated=True)
        self.client.force_login(self.member.user)

    def upload(self, upload):
        return self.client.post(reverse("api:photo"), {"photo": upload})

    def test_a_picture_is_saved_as_a_square_jpeg(self):
        response = self.upload(picture())
        self.assertEqual(response.status_code, 201)
        self.member.refresh_from_db()
        self.assertTrue(self.member.photo)
        with Image.open(self.member.photo.path) as saved:
            self.assertEqual(saved.format, "JPEG")
            self.assertEqual(saved.size, (512, 512))
        self.assertEqual(response.json()["photo"], self.member.photo.url)

    def test_a_file_that_is_not_a_picture_is_refused_whatever_its_name(self):
        fake = SimpleUploadedFile("holiday.jpg", b"<script>alert(1)</script>", content_type="image/jpeg")
        response = self.upload(fake)
        self.assertEqual(response.status_code, 400)
        self.member.refresh_from_db()
        self.assertFalse(self.member.photo)

    def test_a_tiny_picture_is_refused(self):
        self.assertEqual(self.upload(picture((32, 32))).status_code, 400)

    def test_an_oversized_file_is_refused(self):
        big = SimpleUploadedFile("big.png", b"\x89PNG\r\n\x1a\n" + b"0" * (3 * 1024 * 1024 + 1), content_type="image/png")
        self.assertEqual(self.upload(big).status_code, 400)

    def test_a_visitor_cannot_upload(self):
        self.client.logout()
        self.assertIn(self.upload(picture()).status_code, (401, 403))

    def test_replacing_a_photo_removes_the_old_file(self):
        self.upload(picture())
        self.member.refresh_from_db()
        first = self.member.photo.path
        self.upload(picture((400, 400), name="new.png"))
        self.member.refresh_from_db()
        self.assertNotEqual(self.member.photo.path, first)
        with self.assertRaises(FileNotFoundError):
            open(first, "rb")

    def test_removing_a_photo_clears_it_and_deletes_the_file(self):
        self.upload(picture())
        self.member.refresh_from_db()
        path = self.member.photo.path
        response = self.client.post(reverse("api:photo-remove"))
        self.assertEqual(response.status_code, 200)
        self.member.refresh_from_db()
        self.assertFalse(self.member.photo)
        with self.assertRaises(FileNotFoundError):
            open(path, "rb")

    def test_the_tree_shows_photos_and_keeps_members_to_short_names(self):
        self.upload(picture())
        self.member.refresh_from_db()
        as_sponsor = selectors.binary_tree(self.root, self.root, depth=1)
        child = as_sponsor["root"]["left"]
        self.assertEqual(child["photo"], self.member.photo.url)
        self.assertNotEqual(child["name"], self.member.full_name)  # a member sees a short name
        as_admin = selectors.binary_tree(None, self.root, depth=1)
        self.assertEqual(as_admin["root"]["left"]["name"], self.member.full_name)  # staff see the whole name

    def test_the_profile_api_includes_the_photo(self):
        self.upload(picture())
        self.member.refresh_from_db()
        profile = self.client.get(reverse("api:member")).json()
        self.assertEqual(profile["photo"], self.member.photo.url)


class DemoCommandTests(TestCase):
    def test_it_refuses_outside_demonstration_mode(self):
        with self.assertRaises(CommandError) as raised:
            call_command("seed_demo")
        self.assertIn("not demonstration mode", str(raised.exception))
        self.assertFalse(Member.objects.exists())

    @override_settings(DEMO_MODE=True)
    def test_it_refuses_a_database_that_is_not_a_demonstration_one(self):
        with self.assertRaises(CommandError):
            call_command("seed_demo")
        self.assertFalse(Member.objects.exists())

    def test_a_weak_password_is_refused_before_anything_is_written(self):
        from compensation.models import CompensationPlan

        f.superuser("owner")
        with self.assertRaises(CommandError) as raised:
            call_command("seed_demo", into_existing=True, password="short9")
        self.assertIn("password", str(raised.exception).lower())
        self.assertFalse(Member.objects.exists())
        self.assertFalse(CompensationPlan.objects.exists())

    def test_the_same_seed_gives_the_same_people(self):
        from demo.people import make_people

        first, second = make_people(12, 5), make_people(12, 5)
        self.assertEqual(first, second)
        self.assertEqual(len({p.full_name for p in first}), 12)
        self.assertEqual(len({p.email for p in first}), 12)


class SimulationTests(TemporaryMedia):
    def test_a_small_replay_is_complete_and_reconciles(self):
        from demo.simulate import Simulation

        report = Simulation(member_count=10, days=20, seed=3, password="Demo-Passw0rd-Test-91", log=lambda text: None).run()
        self.assertEqual(report.members, 10)
        self.assertEqual(report.problems, [])
        self.assertEqual(report.failed_events, 0)
        self.assertGreater(report.orders, 5)
        self.assertTrue(report.earnings)
        self.assertEqual(Member.objects.filter(photo="").count(), 0)
        self.assertEqual(Member.objects.filter(is_root=True).count(), 1)

    def test_the_replay_puts_history_in_the_past_and_restores_the_clock(self):
        from demo.simulate import Simulation

        Simulation(member_count=8, days=15, seed=4, password="Demo-Passw0rd-Test-91", log=lambda text: None).run()
        now = timezone.now()
        newest = Member.objects.order_by("-created_at").first().created_at
        oldest = Member.objects.order_by("created_at").first().created_at
        self.assertLess(newest, now)
        self.assertLess(oldest, now - timedelta(days=10))
        self.assertLess(abs((timezone.now() - now).total_seconds()), 5)


class PresentationTests(TemporaryMedia):
    """``--presentation``: the administrator and numbered members in a full binary tree, with nothing else."""

    def test_fifteen_numbered_members_fill_four_levels_each_under_their_sponsor(self):
        from demo.simulate import Simulation
        from network.models import BinaryPosition
        from members.models import KycSubmission

        f.superuser("owner")
        f.currency()
        report = Simulation(
            member_count=15, days=30, seed=1, password="Demo-Passw0rd-Test-91", log=lambda text: None, existing=True,
            presentation=True,
        ).run()
        self.assertEqual((report.problems, report.failed_events, report.payouts), ([], 0, {}))
        self.assertEqual(sorted(Member.objects.values_list("full_name", flat=True)), sorted(["Admin"] + [f"Member {n}" for n in range(1, 15)]))
        self.assertEqual(Member.objects.filter(activated_at__isnull=True).count(), 0)
        levels = {}
        for position in BinaryPosition.objects.select_related("member__sponsor_node"):
            levels[position.depth] = levels.get(position.depth, 0) + 1
            self.assertEqual(position.parent_id, position.member.sponsor_node.sponsor_id)
        self.assertEqual(levels, {0: 1, 1: 2, 2: 4, 3: 8})
        self.assertFalse(KycSubmission.objects.exists())


class ExistingDatabaseTests(TemporaryMedia):
    """``--into-existing`` adds to a database that already holds real records, and changes none of them."""

    def run_replay(self, **extra):
        from demo.simulate import Simulation

        return Simulation(
            member_count=8, days=14, seed=2, password="Demo-Passw0rd-Test-91", log=lambda text: None, existing=True, **extra
        ).run()

    def test_real_accounts_and_pending_work_are_left_alone(self):
        owner = f.superuser("owner")
        f.currency()
        real_event = OutboxEvent.objects.create(event_type="real.thing", handler="nobody", dedupe_key="real-1")
        report = self.run_replay()
        owner.refresh_from_db()
        self.assertTrue(owner.check_password(f.PASSWORD))  # not replaced by the demo password
        self.assertEqual(Member.objects.get(is_root=True).user, owner)
        reviewer = owner.__class__.objects.get(username="demo.operations")
        self.assertFalse(reviewer.has_usable_password())
        self.assertFalse(reviewer.is_staff)
        real_event.refresh_from_db()
        self.assertEqual((real_event.status, real_event.attempts), (OutboxStatus.PENDING, 0))
        self.assertEqual(report.problems, [])
        self.assertEqual(report.failed_events, 0)

    def test_it_refuses_when_a_plan_is_already_in_force(self):
        f.active_plan(f.superuser(), referral=[500])
        with self.assertRaises(BusinessError):
            self.run_replay()
        self.assertEqual(PlanVersion.objects.count(), 1)
        self.assertFalse(Member.objects.exists())

    def test_the_command_refuses_when_members_exist(self):
        f.root_member()
        with self.assertRaises(CommandError):
            call_command("seed_demo", into_existing=True)
