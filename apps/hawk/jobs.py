"""
Hawk jobs: which model each job processes, the exact push input Hawk receives, and the
`hawk_hash` bookkeeping that decides when an entity needs processing.

The input builders follow the `<Job>Input` schemas of Hawk's openapi.json. An entity whose input
is incomplete or invalid has no input (None): its `hawk_hash` is null and it is never flagged.
"""

import datetime
import hashlib
import json
import math
import typing
from collections import defaultdict
from dataclasses import dataclass

from django.apps import apps
from django.db import models
from django.db.models.functions import Upper

FILL_PCODE = "fill_pcode"
FILL_EVENT_NARRATIVE = "fill_event_narrative"

DEFAULT_CHUNK_SIZE = 1000

HawkInput = typing.Dict[str, typing.Any]
# (pk, stored hawk_hash, input)
HawkInputRow = typing.Tuple[int, typing.Optional[str], typing.Optional[HawkInput]]


def _json_default(value):
    if isinstance(value, datetime.date):
        return value.isoformat()
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def compute_hawk_hash(data: HawkInput) -> str:
    """sha256 hex of the canonical JSON of a Hawk input."""
    canonical = json.dumps(data, sort_keys=True, separators=(",", ":"), default=_json_default)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


# Input builders on plain values


def _iso3(value) -> typing.Optional[str]:
    if not isinstance(value, str):
        return None
    value = value.strip().upper()
    if len(value) != 3:
        return None
    return value


def _coordinate(value, limit: float) -> typing.Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    if not math.isfinite(value) or not (-limit <= value <= limit):
        return None
    return value


def _date(value) -> typing.Optional[str]:
    if isinstance(value, datetime.datetime):
        value = value.date()
    if not isinstance(value, datetime.date):
        return None
    return value.isoformat()


def fill_pcode_input(lat, lon, iso3) -> typing.Optional[HawkInput]:
    lat = _coordinate(lat, 90)
    lon = _coordinate(lon, 180)
    country_code = _iso3(iso3)
    if lat is None or lon is None or country_code is None:
        return None
    return {"lat": lat, "lon": lon, "country_code": country_code}


def fill_event_narrative_input(
    name,
    start_date,
    end_date,
    countries_iso3: typing.Iterable[typing.Optional[str]],
    cause,
    event_narrative,
) -> typing.Optional[HawkInput]:
    if not isinstance(name, str) or not name.strip():
        return None
    start_date = _date(start_date)
    end_date = _date(end_date)
    if start_date is None or end_date is None:
        return None
    countries = set()
    for value in countries_iso3:
        iso3 = _iso3(value)
        if iso3 is None:
            return None
        countries.add(iso3)
    if not countries:
        return None
    if not isinstance(cause, str) or not cause:
        return None
    if not isinstance(event_narrative, str) or not event_narrative.strip():
        event_narrative = None
    return {
        "name": name,
        "start_date": start_date,
        "end_date": end_date,
        "countries": sorted(countries),
        "cause": cause,
        "event_narrative": event_narrative,
    }


# Model adapters


def _iter_chunks(queryset: models.QuerySet, fields: typing.Sequence[str], chunk_size: int):
    """Yields lists of (pk, *fields) rows, keyset-paginated on pk."""
    queryset = queryset.order_by("pk").values_list("pk", *fields)
    last_pk = None
    while True:
        chunk_qs = queryset if last_pk is None else queryset.filter(pk__gt=last_pk)
        rows = list(chunk_qs[:chunk_size])
        if not rows:
            return
        yield rows
        last_pk = rows[-1][0]


def _iso3_by_iso2(iso2_codes: typing.Iterable[typing.Optional[str]]) -> typing.Dict[str, typing.Optional[str]]:
    """ISO3 codes keyed by upper-cased ISO2 code. When several countries share an ISO2 code, the lowest id wins."""
    codes = {code.upper() for code in iso2_codes if code}
    if not codes:
        return {}
    Country = apps.get_model("country", "Country")
    countries_qs = Country.objects.annotate(iso2_upper=Upper("iso2")).filter(iso2_upper__in=codes).order_by("id")
    mapping: typing.Dict[str, typing.Optional[str]] = {}
    for iso2, iso3 in countries_qs.values_list("iso2_upper", "iso3"):
        mapping.setdefault(iso2, iso3)
    return mapping


def _build_location_input(location) -> typing.Optional[HawkInput]:
    # FigureLocation.country_code holds the ISO2 code.
    country_code = location.country_code
    iso3 = _iso3_by_iso2([country_code]).get(country_code.upper()) if country_code else None
    return fill_pcode_input(location.lat, location.lon, iso3)


def _iter_location_inputs(queryset: models.QuerySet, chunk_size: int) -> typing.Iterator[HawkInputRow]:
    for rows in _iter_chunks(queryset, ("hawk_hash", "lat", "lon", "country_code"), chunk_size):
        iso3_map = _iso3_by_iso2(row[4] for row in rows)
        for pk, hawk_hash, lat, lon, country_code in rows:
            iso3 = iso3_map.get(country_code.upper()) if country_code else None
            yield pk, hawk_hash, fill_pcode_input(lat, lon, iso3)


def _event_cause(event_type) -> typing.Optional[str]:
    if event_type is None:
        return None
    Crisis = apps.get_model("crisis", "Crisis")
    try:
        return Crisis.CRISIS_TYPE(event_type).name.lower()
    except ValueError:
        return None


def _build_event_input(event) -> typing.Optional[HawkInput]:
    return fill_event_narrative_input(
        event.name,
        event.start_date,
        event.end_date,
        list(event.countries.values_list("iso3", flat=True)),
        _event_cause(event.event_type),
        event.event_narrative,
    )


def _iter_event_inputs(queryset: models.QuerySet, chunk_size: int) -> typing.Iterator[HawkInputRow]:
    EventCountry = queryset.model.countries.through
    fields = ("hawk_hash", "name", "start_date", "end_date", "event_type", "event_narrative")
    for rows in _iter_chunks(queryset, fields, chunk_size):
        countries = defaultdict(list)
        event_countries_qs = EventCountry.objects.filter(event_id__in=[row[0] for row in rows])
        for event_id, iso3 in event_countries_qs.values_list("event_id", "country__iso3"):
            countries[event_id].append(iso3)
        for pk, hawk_hash, name, start_date, end_date, event_type, event_narrative in rows:
            yield (
                pk,
                hawk_hash,
                fill_event_narrative_input(
                    name,
                    start_date,
                    end_date,
                    countries[pk],
                    _event_cause(event_type),
                    event_narrative,
                ),
            )


@dataclass(frozen=True)
class HawkJob:
    name: str
    model_label: str
    # Model fields that feed the input; m2m inputs are tracked by their own signal.
    input_fields: typing.FrozenSet[str]
    # Fields Hawk writes back.
    output_fields: typing.Tuple[str, ...]
    # Output fields that only Hawk writes; users cannot edit them (see HawkProcessingModel.save).
    hawk_only_output_fields: typing.Tuple[str, ...]
    _build_input: typing.Callable[[models.Model], typing.Optional[HawkInput]]
    _iter_inputs: typing.Callable[[models.QuerySet, int], typing.Iterator[HawkInputRow]]

    @property
    def model(self) -> typing.Type[models.Model]:
        return apps.get_model(self.model_label)

    def build_input(self, instance: models.Model) -> typing.Optional[HawkInput]:
        """The push input of one entity, or None when it is incomplete or invalid."""
        return self._build_input(instance)

    def iter_inputs(
        self,
        queryset: models.QuerySet,
        chunk_size: int = DEFAULT_CHUNK_SIZE,
    ) -> typing.Iterator[HawkInputRow]:
        """(pk, stored hawk_hash, input) for each row, in pk order, reading `chunk_size` rows at a time."""
        return self._iter_inputs(queryset, chunk_size)


HAWK_JOBS: typing.Dict[str, HawkJob] = {
    job.name: job
    for job in [
        HawkJob(
            name=FILL_PCODE,
            model_label="entry.FigureLocation",
            input_fields=frozenset({"lat", "lon", "country_code"}),
            output_fields=("pcode", "pcode_source", "pcode_accuracy"),
            hawk_only_output_fields=(),
            _build_input=_build_location_input,
            _iter_inputs=_iter_location_inputs,
        ),
        HawkJob(
            name=FILL_EVENT_NARRATIVE,
            model_label="event.Event",
            input_fields=frozenset({"name", "start_date", "end_date", "event_type", "event_narrative"}),
            output_fields=("event_narrative_hawk",),
            hawk_only_output_fields=("event_narrative_hawk",),
            _build_input=_build_event_input,
            _iter_inputs=_iter_event_inputs,
        ),
    ]
}


def get_job_for_model(model: typing.Type[models.Model]) -> HawkJob:
    label = model._meta.concrete_model._meta.label
    for job in HAWK_JOBS.values():
        if job.model_label == label:
            return job
    raise KeyError(f"No Hawk job for {label}")


# Values that flag an entity for processing. `hawk_request_count` counts the pushes since the
# entity was last flagged.
FLAG_VALUES: typing.Dict[str, typing.Any] = {
    "hawk_processing_needed": True,
    "hawk_last_sent": None,
    "hawk_request_count": 0,
}


def hash_change_values(new_hash: typing.Optional[str]) -> typing.Dict[str, typing.Any]:
    """
    Bookkeeping values for an entity whose `hawk_hash` changes to `new_hash`. A valid hash flags
    the entity; a null hash (invalid input) clears the flag.
    """
    if new_hash is None:
        return {"hawk_hash": None, "hawk_processing_needed": False}
    return {"hawk_hash": new_hash, **FLAG_VALUES}


def recompute_hawk_hash(queryset: models.QuerySet, chunk_size: int = DEFAULT_CHUNK_SIZE) -> int:
    """
    Recomputes `hawk_hash` for the rows of `queryset` and returns how many rows changed.

    Changed rows get `hash_change_values`. Writes go through `bulk_update`, so `modified_at`
    stays as it is and no save signals fire.
    """
    model = queryset.model
    job = get_job_for_model(model)
    changed = 0
    # Rows to write, keyed by the fields they set.
    pending: typing.Dict[typing.Tuple[str, ...], typing.List[models.Model]] = defaultdict(list)

    def _flush(fields: typing.Tuple[str, ...]):
        nonlocal changed
        rows = pending.pop(fields, None)
        if rows:
            model._default_manager.bulk_update(rows, list(fields))
            changed += len(rows)

    for pk, stored_hash, data in job.iter_inputs(queryset, chunk_size):
        new_hash = None if data is None else compute_hawk_hash(data)
        if new_hash == stored_hash:
            continue
        values = hash_change_values(new_hash)
        fields = tuple(values)
        pending[fields].append(model(pk=pk, **values))
        if len(pending[fields]) >= chunk_size:
            _flush(fields)
    for fields in list(pending):
        _flush(fields)
    return changed
