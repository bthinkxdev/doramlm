"""Create the administrator role groups and optionally assign a user to one.

Usage:
    python manage.py seed_dashboard_roles
    python manage.py seed_dashboard_roles --user admin --role SuperAdmin
"""

from __future__ import annotations

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management.base import BaseCommand, CommandError

from dashboard.permissions import ROLE_PERMISSIONS

User = get_user_model()


class Command(BaseCommand):
    help = "Create administrator role groups and optionally assign a user."

    def add_arguments(self, parser):
        parser.add_argument("--user", help="Username to add to a role.")
        parser.add_argument("--role", choices=list(ROLE_PERMISSIONS), default="SuperAdmin")

    def handle(self, *args, **options):
        for name in ROLE_PERMISSIONS:
            _, created = Group.objects.get_or_create(name=name)
            self.stdout.write(f"Role '{name}' {'created' if created else 'already exists'}.")
        username = options.get("user")
        if username:
            user = User.objects.filter(username=username).first()
            if user is None:
                raise CommandError(f"User '{username}' not found.")
            user.groups.add(Group.objects.get(name=options["role"]))
            self.stdout.write(self.style.SUCCESS(f"Added '{username}' to '{options['role']}'."))
