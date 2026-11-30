"""Volume and qualification history is permanent."""

from django.db import migrations

from core.db import append_only


class Migration(migrations.Migration):
    dependencies = [("compensation", "0002_initial")]

    operations = append_only('compensation_binaryvolumeentry', 'compensation_personalvolumeentry', 'compensation_rowevent')
