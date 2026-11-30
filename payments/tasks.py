from celery import shared_task

from payments import services
from payments.models import Refund, RefundMethod, RefundStatus


@shared_task(name="payments.tasks.reconcile_pending_payments")
def reconcile_pending_payments() -> int:
    from payments import refunds

    pending = Refund.objects.filter(method=RefundMethod.RAZORPAY, status=RefundStatus.REQUESTED)
    for refund_id in pending.values_list("pk", flat=True):
        refunds.submit_to_provider(refund_id)
    return services.reconcile_pending_payments()
