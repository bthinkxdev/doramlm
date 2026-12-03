"""Fill a demonstration database with an invented, fully calculated network.

Usage in a separate demonstration database (DJANGO_SETTINGS_MODULE=config.settings.demo)::

    python manage.py migrate
    python manage.py seed_demo

Or, only when you really want invented members inside the database you already use::

    python manage.py seed_demo --into-existing

Both refuse to run when the database already holds members, so a network is never seeded twice. The
first also refuses outside demonstration mode, so it cannot touch a real database by accident.
"""

from __future__ import annotations

from django.conf import settings
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import connection

from members.models import Member


class Command(BaseCommand):
    help = "Create invented members, orders, earnings and withdrawals for a client demonstration."

    def add_arguments(self, parser):
        parser.add_argument("--members", type=int, default=48, help="Members to create (8 to 300).")
        parser.add_argument("--days", type=int, default=60, help="Days of history to replay (14 to 180).")
        parser.add_argument("--seed", type=int, default=7, help="The same seed gives the same people.")
        parser.add_argument("--password", default="", help="Password for every demo account (random if omitted).")
        parser.add_argument(
            "--presentation",
            action="store_true",
            help="A tidy network for showing the system: the administrator plus Member 1, Member 2 and so on in a full "
            "binary tree, everyone activated by a purchase, and no identity checks, banks or withdrawals.",
        )
        parser.add_argument(
            "--into-existing",
            action="store_true",
            help="Add the invented network to the CURRENT database, keeping everything already in it. "
            "Back the database up first.",
        )

    def handle(self, *args, **options):
        existing = options["into_existing"]
        if not existing:
            if not getattr(settings, "DEMO_MODE", False):
                raise CommandError(
                    "Refusing to run: this is not demonstration mode. Set DJANGO_SETTINGS_MODULE=config.settings.demo, "
                    "or pass --into-existing to add the network to the current database."
                )
            if connection.settings_dict["NAME"] and "demo" not in str(connection.settings_dict["NAME"]).lower():
                raise CommandError("Refusing to run: the database is not a demonstration database.")
        if Member.objects.exists():
            raise CommandError(
                "Refusing to run: this database already has members. Use a database with no members "
                "(for a demonstration database: delete db.demo.sqlite3, demo_media and demo_private_media, "
                "then run migrate)."
            )
        if options["password"]:
            # Checked first: a rejection halfway through would leave a half-built network behind.
            try:
                validate_password(options["password"])
            except ValidationError as exc:
                raise CommandError("The password is not acceptable: " + " ".join(exc.messages)) from exc
        members, days = options["members"], options["days"]
        if not 8 <= members <= 300 or not 14 <= days <= 180:
            raise CommandError("--members must be 8 to 300 and --days 14 to 180.")

        from demo.simulate import Simulation, new_password

        password = options["password"] or new_password()
        target = "the current database" if existing else "the demonstration database"
        self.stdout.write(f"Replaying {days} days with {members} invented members into {target}...")
        report = Simulation(
            member_count=members, days=days, seed=options["seed"], password=password, log=self.stdout.write,
            existing=existing, presentation=options["presentation"],
        ).run()

        self.stdout.write(self.style.SUCCESS("Done."))
        self.stdout.write(f"  Members: {report.members}   Orders: {report.orders}   Sales: INR {report.sales_paise / 100:,.2f}")
        self.stdout.write(f"  Earnings recorded: {dict(sorted(report.earnings.items()))}")
        self.stdout.write(f"  Withdrawals: {report.payouts}")
        if report.skipped:
            self.stdout.write(f"  Steps the rules declined: {dict(report.skipped)}")
        if report.failed_events:
            self.stdout.write(self.style.WARNING(f"  Background events not completed: {report.failed_events}"))
        if report.problems:
            self.stdout.write(self.style.ERROR("  Reconciliation problems:"))
            for problem in report.problems:
                self.stdout.write(f"    - {problem}")
        else:
            self.stdout.write(self.style.SUCCESS("  Ledger and withdrawals reconcile."))
        self.stdout.write("")
        if existing:
            self.stdout.write(f"  Administrator:  {report.admin_username} (existing account, password unchanged; now the root member)")
            self.stdout.write(f"  Member password: {password}")
        else:
            self.stdout.write(f"  Administrator:  {report.admin_username} / {password}")
            self.stdout.write(f"  Operations:     {report.ops_username} / {password}")
        self.stdout.write("  Members (same password):")
        for member_id, username, name in report.logins:
            self.stdout.write(f"    {member_id}  {username}  ({name})")
