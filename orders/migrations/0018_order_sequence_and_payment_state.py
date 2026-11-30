"""
Order numbers from a sequence, and payment state derived from existing payment records.

``paid_at`` is filled for historical payments for reporting only; no events are published, so
no commission is ever created for orders that predate the platform.
"""

from django.db import migrations

from core.db import PostgresSQL

CREATE_SEQUENCE = "CREATE SEQUENCE IF NOT EXISTS orders_order_number_seq START WITH 3000;"
SYNC_SEQUENCE = """
SELECT setval(
    'orders_order_number_seq',
    GREATEST(
        COALESCE((SELECT MAX(substring(order_number FROM 2)::bigint) FROM orders_order
                  WHERE order_number ~ '^#[0-9]{1,15}$'), 0) + 1,
        3000),
    false);
"""


def backfill(apps, schema_editor):
    Order = apps.get_model("orders", "Order")
    Payment = apps.get_model("payments", "PaymentTransaction")
    first_paid: dict[int, object] = {}
    for tx in Payment.objects.filter(status="success").order_by("updated_at").iterator():
        first_paid.setdefault(tx.order_id, tx.updated_at)
    for order in Order.objects.filter(pk__in=first_paid).iterator():
        Order.objects.filter(pk=order.pk).update(
            paid_at=first_paid[order.pk],
            payment_state="refunded" if order.order_status == "refunded" else "captured",
        )
    refunded = Payment.objects.filter(status="refunded").values_list("order_id", flat=True)
    Order.objects.filter(pk__in=list(refunded), paid_at__isnull=True).update(payment_state="refunded")


class Migration(migrations.Migration):
    dependencies = [
        ("orders", "0017_order_paid_at_order_payment_state_and_more"),
        ("payments", "0005_refund_refundline_alter_paymenttransaction_status_and_more"),
    ]
    operations = [
        PostgresSQL(CREATE_SEQUENCE, "DROP SEQUENCE IF EXISTS orders_order_number_seq;"),
        PostgresSQL(SYNC_SEQUENCE, migrations.RunSQL.noop),
        migrations.RunPython(backfill, migrations.RunPython.noop),
    ]
