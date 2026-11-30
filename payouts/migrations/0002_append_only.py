"""Withdrawal history is permanent."""

from django.db import migrations

from core.db import append_only


class Migration(migrations.Migration):
    dependencies = [("payouts", "0001_initial")]

    operations = append_only('payouts_payoutevent')
