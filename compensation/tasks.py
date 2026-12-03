from celery import shared_task

from compensation.services import binary, earnings, pairs


@shared_task(name="compensation.tasks.release_due_commissions")
def release_due_commissions() -> int:
    return earnings.release_due()


@shared_task(name="compensation.tasks.run_binary_matching")
def run_binary_matching() -> int:
    return binary.run_matching()


@shared_task(name="compensation.tasks.run_pair_settlement")
def run_pair_settlement() -> int:
    return pairs.run_settlement()
