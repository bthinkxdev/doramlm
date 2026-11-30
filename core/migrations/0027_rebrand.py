"""
Apply the new brand to a store that still carries the old default branding.

Values an administrator customised are left alone. The previous values are written to the audit
trail, and the old logo file stays on disk.
"""

from django.db import migrations

OLD_NAMES = ("yarn guy", "the yarn guy", "floward", "desert star", "desert tech")


def rebrand(apps, schema_editor):
    SiteSettings = apps.get_model("core", "SiteSettings")
    AuditLog = apps.get_model("audit", "AuditLog")
    for site in SiteSettings.objects.all():
        if site.site_name.strip().lower() not in OLD_NAMES:
            continue
        before = {
            "site_name": site.site_name,
            "logo": site.logo.name if site.logo else "",
            "primary_color": site.primary_color,
            "secondary_color": site.secondary_color,
            "font_family": site.font_family,
        }
        after = {
            "site_name": "Nexus Network",
            "logo": "",
            "primary_color": "#174C3C",
            "secondary_color": "#82A995",
            "font_family": "Inter, system-ui, sans-serif",
        }
        SiteSettings.objects.filter(pk=site.pk).update(**after)
        AuditLog.objects.create(
            action="settings.rebranded",
            entity_type="core.sitesettings",
            entity_id=str(site.pk),
            before=before,
            after=after,
            reason="Platform rebrand",
        )


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0026_alter_sitesettings_primary_color_and_more"),
        ("audit", "0001_initial"),
    ]
    operations = [migrations.RunPython(rebrand, migrations.RunPython.noop)]
