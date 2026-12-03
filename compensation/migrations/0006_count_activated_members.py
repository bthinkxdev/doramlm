"""
Count the members who were already activated before pair income existed.

Their rows must be right on the day pairs are switched on. Nothing is paid for them: the pairs
they form are older than any plan that pays pairs, and are never calculated retroactively.
"""

from django.db import migrations

from compensation.pair_math import row_counts


def count_activated(apps, schema_editor):
    Member = apps.get_model("members", "Member")
    Position = apps.get_model("network", "BinaryPosition")
    Credit = apps.get_model("compensation", "PairCredit")
    Counter = apps.get_model("compensation", "PairCounter")

    activated = set(Member.objects.filter(activated_at__isnull=False).values_list("pk", flat=True))
    positions = list(Position.objects.values_list("path", "member_id"))
    active_paths = [path for path, member_id in positions if member_id in activated]
    counts = row_counts(active_paths, dict(positions))

    Credit.objects.bulk_create(
        [Credit(member_id=member_id) for _, member_id in positions if member_id in activated],
        batch_size=1000,
        ignore_conflicts=True,
    )
    Counter.objects.bulk_create(
        [Counter(member_id=member_id, row=row, left=left, right=right) for (member_id, row), (left, right) in counts.items()],
        batch_size=1000,
        ignore_conflicts=True,
    )


class Migration(migrations.Migration):
    dependencies = [
        ("compensation", "0005_pairs_joining_and_repurchase"),
        ("members", "0004_member_photo"),
        ("network", "0001_initial"),
    ]
    operations = [migrations.RunPython(count_activated, migrations.RunPython.noop)]
