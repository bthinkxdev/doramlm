"""
The project is named "Dora LLM". Only the previous default name is replaced; a name an
administrator chose is kept. The change is written to the audit trail.
"""

import django.core.validators
from django.db import migrations, models


def rename(apps, schema_editor):
    SiteSettings = apps.get_model("core", "SiteSettings")
    AuditLog = apps.get_model("audit", "AuditLog")
    for site in SiteSettings.objects.filter(site_name="Nexus Network"):
        SiteSettings.objects.filter(pk=site.pk).update(site_name="Dora LLM")
        AuditLog.objects.create(
            action="settings.rebranded",
            entity_type="core.sitesettings",
            entity_id=str(site.pk),
            before={"site_name": site.site_name},
            after={"site_name": "Dora LLM"},
            reason="Project renamed",
        )


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0027_rebrand"),
        ("audit", "0001_initial"),
    ]
    operations = [
        migrations.AddField(
            model_name="sitesettings",
            name="member_id_prefix",
            field=models.CharField(
                default="DL",
                help_text="Starts the ID of every new member, e.g. DL0000001. Existing IDs never change.",
                max_length=4,
                validators=[
                    django.core.validators.RegexValidator("^[A-Z]{1,4}$", "Use one to four capital letters.")
                ],
                verbose_name="Member ID prefix",
            ),
        ),
        migrations.AlterField(
            model_name="sitesettings",
            name="site_name",
            field=models.CharField(
                default="Dora LLM",
                help_text="Shown on every screen, in emails and on invoices.",
                max_length=120,
                verbose_name="Project name",
            ),
        ),
        migrations.RunPython(rename, migrations.RunPython.noop),
    ]
