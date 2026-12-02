"""Check that the audit trail has not been changed, shortened or added to outside the application."""

from django.core.management.base import BaseCommand, CommandError

from audit.services import verify_chain


class Command(BaseCommand):
    help = "Verify the audit trail's hash chain. Exits with an error if anything does not match."

    def add_arguments(self, parser):
        parser.add_argument("--last", type=int, default=0, help="Only check the most recent N entries.")

    def handle(self, *args, **options):
        result = verify_chain(last=options["last"] or None)
        self.stdout.write(f"Checked {result['checked']} hashed entries.")
        if result["problems"]:
            for problem in result["problems"][:50]:
                self.stderr.write(problem)
            raise CommandError(f"The audit trail does not verify: {len(result['problems'])} problem(s).")
        self.stdout.write(self.style.SUCCESS("The audit trail verifies."))
