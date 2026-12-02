"""The audit trail is tamper-evident: a changed, removed or inserted entry is detected."""

from __future__ import annotations

import io
import unittest

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import TestCase

from audit import services as audit
from audit.models import AuditLog
from tests_platform import factories as f


def write(n: int = 3):
    admin = f.superuser()
    return [
        audit.record(action=f"test.step_{i}", actor=admin, before={"n": i}, after={"n": i + 1}, reason=f"because {i}")
        for i in range(n)
    ]


class ChainTests(TestCase):
    def test_every_entry_holds_the_hash_of_the_one_before(self):
        first, second, third = write()
        self.assertEqual(first.prev_hash, "")
        self.assertEqual((second.prev_hash, third.prev_hash), (first.entry_hash, second.entry_hash))
        self.assertEqual(len({first.entry_hash, second.entry_hash, third.entry_hash}), 3)
        self.assertEqual(audit.verify_chain(), {"checked": 3, "problems": []})

    def test_a_chain_still_verifies_after_a_database_round_trip(self):
        audit.record(action="test.rich", before={"a": [1, 2.5, "é"], "b": None}, after={"z": {"y": 1, "x": 2}}, reason="ünï")
        write(2)
        self.assertEqual(audit.verify_chain()["problems"], [])
        self.assertEqual(audit.verify_chain(last=2)["problems"], [])

    def test_secrets_stay_redacted_and_are_covered_by_the_hash(self):
        entry = audit.record(action="test.secret", after={"password": "hunter2", "name": "x"})
        self.assertEqual(entry.after["password"], "[redacted]")
        self.assertEqual(audit.verify_chain()["problems"], [])

    def test_the_command_reports_success(self):
        write()
        out = io.StringIO()
        call_command("verify_audit_chain", stdout=out)
        self.assertIn("verifies", out.getvalue())

    def test_entries_from_before_the_chain_are_not_a_problem(self):
        AuditLog.objects.create(action="legacy.entry")  # no hash, as written before the chain existed
        write()
        self.assertEqual(audit.verify_chain()["problems"], [])


@unittest.skipIf(connection.vendor == "postgresql", "PostgreSQL refuses these edits outright; the trigger tests cover that")
class TamperingTests(TestCase):
    """SQLite has no trigger, so an edit can be made here; the chain is what must notice it."""

    def setUp(self):
        self.entries = write(4)

    def test_a_changed_entry_is_detected(self):
        AuditLog.objects.filter(pk=self.entries[1].pk).update(reason="rewritten")
        problems = audit.verify_chain()["problems"]
        self.assertTrue(any(f"#{self.entries[1].pk}" in p and "content" in p for p in problems), problems)

    def test_a_removed_entry_is_detected(self):
        AuditLog.objects.filter(pk=self.entries[1].pk).delete()
        problems = audit.verify_chain()["problems"]
        self.assertTrue(any(f"#{self.entries[2].pk}" in p and "link" in p for p in problems), problems)

    def test_an_entry_slipped_in_without_a_hash_is_detected(self):
        AuditLog.objects.create(action="forged.entry")
        self.assertTrue(any("without a hash" in p for p in audit.verify_chain()["problems"]))

    def test_the_command_fails_loudly(self):
        AuditLog.objects.filter(pk=self.entries[0].pk).update(action="forged.action")
        with self.assertRaises(CommandError):
            call_command("verify_audit_chain", stdout=io.StringIO(), stderr=io.StringIO())

    def test_checking_only_the_latest_entries_still_sees_recent_tampering(self):
        AuditLog.objects.filter(pk=self.entries[3].pk).update(reason="late edit")
        self.assertTrue(audit.verify_chain(last=2)["problems"])
