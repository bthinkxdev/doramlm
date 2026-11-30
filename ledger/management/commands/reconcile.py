"""Prove the money, token and withdrawal records agree. Exits non-zero when they do not."""

from django.core.management.base import BaseCommand, CommandError

from events.models import OutboxEvent, OutboxStatus
from ledger.tasks import run_reconciliation


class Command(BaseCommand):
    help = "Reconcile the cash ledger, token ledger and withdrawals, and report stuck background work."

    def handle(self, *args, **options):
        problems = run_reconciliation()
        dead = OutboxEvent.objects.filter(status=OutboxStatus.DEAD).count()
        if dead:
            problems.append(f"{dead} background task(s) gave up and need attention (Admin portal > Background work)")
        waiting = OutboxEvent.objects.filter(status__in=[OutboxStatus.PENDING, OutboxStatus.FAILED]).count()
        self.stdout.write(f"Background work waiting: {waiting}")
        if problems:
            for problem in problems:
                self.stderr.write(problem)
            raise CommandError(f"{len(problems)} problem(s) found.")
        self.stdout.write(self.style.SUCCESS("Ledger, tokens and withdrawals reconcile."))
