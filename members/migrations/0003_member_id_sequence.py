from django.db import migrations

from core.db import PostgresSQL


class Migration(migrations.Migration):
    dependencies = [("members", "0002_append_only")]
    operations = [
        PostgresSQL(
            "CREATE SEQUENCE IF NOT EXISTS members_member_id_seq START WITH 1;",
            "DROP SEQUENCE IF EXISTS members_member_id_seq;",
        )
    ]
