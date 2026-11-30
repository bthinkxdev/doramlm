"""Token history is permanent."""

from django.db import migrations

from core.db import append_only


class Migration(migrations.Migration):
    dependencies = [("tokens", "0001_initial")]

    operations = append_only('tokens_tokenentry')
