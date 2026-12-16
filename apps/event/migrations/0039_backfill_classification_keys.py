from django.db import migrations
from apps.contrib.models import backfill_keys

MODEL_NAMES = (
    "Violence",
    "ViolenceSubType",
    "DisasterCategory",
    "DisasterSubCategory",
    "DisasterType",
    "DisasterSubType",
)


def backfill(apps, schema_editor):
    backfill_keys(apps, "event", MODEL_NAMES)


class Migration(migrations.Migration):

    dependencies = [
        ("event", "0038_auto_20261209_0906"),
    ]

    operations = [
        migrations.RunPython(backfill, migrations.RunPython.noop),
    ]
