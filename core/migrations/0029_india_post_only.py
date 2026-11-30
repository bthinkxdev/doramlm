"""
India Post is the only active courier. A store set to a courier that is now switched off moves to
India Post; the change is written to the audit trail. Orders keep the courier they were given.
"""

from django.db import migrations, models


def use_india_post(apps, schema_editor):
    SiteSettings = apps.get_model("core", "SiteSettings")
    AuditLog = apps.get_model("audit", "AuditLog")
    for site in SiteSettings.objects.exclude(shipping_carrier="indiapost"):
        SiteSettings.objects.filter(pk=site.pk).update(shipping_carrier="indiapost")
        AuditLog.objects.create(
            action="settings.carrier_changed",
            entity_type="core.sitesettings",
            entity_id=str(site.pk),
            before={"shipping_carrier": "(switched off)"},
            after={"shipping_carrier": "indiapost"},
            reason="Courier switched off",
        )


class Migration(migrations.Migration):
    dependencies = [("core", "0028_dora_brand")]
    operations = [
        migrations.AlterField(
            model_name="sitesettings",
            name="shipping_carrier",
            field=models.CharField(
                blank=True,
                choices=[("indiapost", "India Post (Speed Post / Parcel)")],
                default="indiapost",
                help_text="Select default courier used for automatic order dispatch.",
                max_length=20,
                verbose_name="Active Shipping Carrier",
            ),
        ),
        migrations.RunPython(use_india_post, migrations.RunPython.noop),
    ]
