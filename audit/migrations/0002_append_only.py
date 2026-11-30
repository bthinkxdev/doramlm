"""Audit entries cannot be changed or removed."""

from django.db import migrations

from core.db import append_only


class Migration(migrations.Migration):
    dependencies = [("audit", "0001_initial")]

    operations = append_only('audit_auditlog')
