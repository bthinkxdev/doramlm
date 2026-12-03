import logging

from celery import shared_task

from ledger import selectors

logger = logging.getLogger(__name__)


@shared_task(name="ledger.tasks.run_reconciliation")
def run_reconciliation() -> list[str]:
    from compensation.services.pairs import verify as verify_pairs
    from tokens.selectors import reconcile as reconcile_tokens

    from payouts.services import reconcile as reconcile_payouts

    problems = selectors.reconcile() + reconcile_tokens() + reconcile_payouts() + verify_pairs()
    for problem in problems:
        logger.critical("RECONCILIATION FAILURE: %s", problem)
    return problems
