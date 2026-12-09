from django.db import migrations

from apps.contrib.models import backfill_keys


def backfill(apps, schema_editor):
    backfill_keys(apps, "country", ["GeographicalGroup"])


class Migration(migrations.Migration):

    dependencies = [
        ("country", "0025_geographicalgroup_key"),
    ]

    operations = [
        migrations.RunPython(backfill, migrations.RunPython.noop),
    ]
