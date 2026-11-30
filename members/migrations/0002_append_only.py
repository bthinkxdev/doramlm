"""Member status history is permanent."""

from django.db import migrations

from core.db import append_only


class Migration(migrations.Migration):
    dependencies = [("members", "0001_initial")]

    operations = append_only('members_memberstatushistory')
