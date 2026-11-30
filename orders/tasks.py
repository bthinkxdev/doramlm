from celery import shared_task

from orders import services


@shared_task(name="orders.tasks.cancel_stale_pending_orders")
def cancel_stale_pending_orders() -> int:
    return services.cancel_stale_pending_orders()
