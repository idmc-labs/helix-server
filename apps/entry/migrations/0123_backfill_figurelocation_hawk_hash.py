"""
Backfills FigureLocation.hawk_hash without flagging anything.

The input and hash logic is a copy of apps.hawk.jobs (fill_pcode) as of this migration, so later
changes there do not change what this migration does.
"""

import hashlib
import json
import math

from django.db import migrations

BATCH_SIZE = 5000


def _hawk_hash(data):
    canonical = json.dumps(data, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _coordinate(value, limit):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    if not math.isfinite(value) or not (-limit <= value <= limit):
        return None
    return value


def _fill_pcode_hash(lat, lon, iso3):
    lat = _coordinate(lat, 90)
    lon = _coordinate(lon, 180)
    iso3 = iso3.strip().upper() if isinstance(iso3, str) else None
    if lat is None or lon is None or not iso3 or len(iso3) != 3:
        return None
    return _hawk_hash({"lat": lat, "lon": lon, "country_code": iso3})


def backfill_hawk_hash(apps, schema_editor):
    FigureLocation = apps.get_model("entry", "FigureLocation")
    Country = apps.get_model("country", "Country")

    iso3_map = {}
    for iso2, iso3 in Country.objects.filter(iso2__isnull=False).order_by("id").values_list("iso2", "iso3"):
        iso3_map.setdefault(iso2.upper(), iso3)

    table = schema_editor.quote_name(FigureLocation._meta.db_table)
    last_pk = 0
    while True:
        rows = list(
            FigureLocation.objects.filter(pk__gt=last_pk)
            .order_by("pk")
            .values_list("pk", "lat", "lon", "country_code")[:BATCH_SIZE]
        )
        if not rows:
            return
        last_pk = rows[-1][0]

        params = []
        for pk, lat, lon, country_code in rows:
            hawk_hash = _fill_pcode_hash(lat, lon, iso3_map.get(country_code.upper()) if country_code else None)
            if hawk_hash is not None:
                params.extend([pk, hawk_hash])
        if not params:
            continue
        values = ", ".join(["(%s, %s)"] * (len(params) // 2))
        with schema_editor.connection.cursor() as cursor:
            cursor.execute(
                f"UPDATE {table} AS t SET hawk_hash = v.hawk_hash"
                f" FROM (VALUES {values}) AS v(id, hawk_hash) WHERE t.id = v.id",
                params,
            )


class Migration(migrations.Migration):
    # Each batch commits on its own, so a large table is not updated in one long transaction.
    atomic = False

    dependencies = [
        ("country", "0024_country_search_trgm_idx"),
        ("entry", "0122_figurelocation_hawk_fields"),
    ]

    operations = [
        migrations.RunPython(backfill_hawk_hash, migrations.RunPython.noop),
    ]
