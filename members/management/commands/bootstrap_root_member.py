from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from core.exceptions import BusinessError
from members.services import bootstrap_root


class Command(BaseCommand):
    help = "Create the root network member for an existing superuser."

    def add_arguments(self, parser):
        parser.add_argument("username")
        parser.add_argument("--full-name", required=True)
        parser.add_argument("--mobile", required=True)

    def handle(self, *args, **options):
        user = get_user_model().objects.filter(username=options["username"]).first()
        if user is None:
            raise CommandError("No such user. Run createsuperuser first.")
        try:
            member = bootstrap_root(user=user, full_name=options["full_name"], mobile=options["mobile"])
        except BusinessError as exc:
            raise CommandError(exc.message) from exc
        self.stdout.write(
            self.style.SUCCESS(f"Root member {member.member_id}, referral code {member.referral_code}")
        )
