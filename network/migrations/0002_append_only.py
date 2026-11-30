"""Placement history is permanent."""

from django.db import migrations

from core.db import append_only


class Migration(migrations.Migration):
    dependencies = [("network", "0001_initial")]

    operations = append_only('network_placementhistory')
