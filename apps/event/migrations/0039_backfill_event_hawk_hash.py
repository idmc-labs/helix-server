"""
Backfills Event.hawk_hash without flagging anything.

The input and hash logic is a copy of apps.hawk.jobs (fill_event_narrative) as of this migration,
so later changes there do not change what this migration does.
"""

import hashlib
import json
from collections import defaultdict

from django.db import migrations

BATCH_SIZE = 2000

# Crisis.CRISIS_TYPE
EVENT_CAUSES = {0: "conflict", 1: "disaster", 2: "other"}


def _hawk_hash(data):
    canonical = json.dumps(data, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _fill_event_narrative_hash(name, start_date, end_date, countries_iso3, event_type, event_narrative):
    if not isinstance(name, str) or not name.strip():
        return None
    if start_date is None or end_date is None:
        return None
    countries = set()
    for iso3 in countries_iso3:
        iso3 = iso3.strip().upper() if isinstance(iso3, str) else None
        if not iso3 or len(iso3) != 3:
            return None
        countries.add(iso3)
    if not countries:
        return None
    cause = EVENT_CAUSES.get(event_type)
    if cause is None:
        return None
    if not isinstance(event_narrative, str) or not event_narrative.strip():
        event_narrative = None
    return _hawk_hash(
        {
            "name": name,
            "start_date": start_date.isoformat(),
            "end_date": end_date.isoformat(),
            "countries": sorted(countries),
            "cause": cause,
            "event_narrative": event_narrative,
        }
    )


def backfill_hawk_hash(apps, schema_editor):
    Event = apps.get_model("event", "Event")
    EventCountry = Event._meta.get_field("countries").remote_field.through

    table = schema_editor.quote_name(Event._meta.db_table)
    last_pk = 0
    while True:
        rows = list(
            Event.objects.filter(pk__gt=last_pk)
            .order_by("pk")
            .values_list("pk", "name", "start_date", "end_date", "event_type", "event_narrative")[:BATCH_SIZE]
        )
        if not rows:
            return
        last_pk = rows[-1][0]

        countries = defaultdict(list)
        event_countries_qs = EventCountry.objects.filter(event_id__in=[row[0] for row in rows])
        for event_id, iso3 in event_countries_qs.values_list("event_id", "country__iso3"):
            countries[event_id].append(iso3)

        params = []
        for pk, name, start_date, end_date, event_type, event_narrative in rows:
            hawk_hash = _fill_event_narrative_hash(
                name,
                start_date,
                end_date,
                countries[pk],
                event_type,
                event_narrative,
            )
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
        ("event", "0038_event_hawk_fields"),
    ]

    operations = [
        migrations.RunPython(backfill_hawk_hash, migrations.RunPython.noop),
    ]
