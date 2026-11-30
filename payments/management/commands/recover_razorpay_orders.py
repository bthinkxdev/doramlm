from django.core.management.base import BaseCommand, CommandError

from payments import razorpay
from payments.services import reconcile_pending_payments


class Command(BaseCommand):
    help = "Ask Razorpay about unconfirmed payments and settle the ones that were paid."

    def add_arguments(self, parser):
        parser.add_argument("--minutes", type=int, default=15, help="Minimum age of the attempt.")
        parser.add_argument("--days", type=int, default=7, help="Maximum age of the attempt.")

    def handle(self, *args, **options):
        if not razorpay.is_configured():
            raise CommandError("Set RAZORPAY_KEY_ID and RAZORPAY_KEY_SECRET first.")
        settled = reconcile_pending_payments(
            older_than_minutes=options["minutes"], newer_than_days=options["days"]
        )
        self.stdout.write(self.style.SUCCESS(f"Settled {settled} payment(s)."))
