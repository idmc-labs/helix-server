import datetime
import hashlib
import math

from django.test import SimpleTestCase

from apps.crisis.models import Crisis
from apps.entry.models import FigureLocation
from apps.event.models import Event
from apps.hawk.jobs import (
    FILL_EVENT_NARRATIVE,
    FILL_PCODE,
    HAWK_JOBS,
    compute_hawk_hash,
    fill_event_narrative_input,
    fill_pcode_input,
    get_job_for_model,
)
from utils.factories import CountryFactory, EventFactory, FigureLocationFactory
from utils.tests import HelixTestCase


class TestComputeHawkHash(SimpleTestCase):
    def test_hash_is_sha256_of_canonical_json(self):
        data = {"lon": 85.3, "lat": 27.7, "country_code": "NPL"}
        expected = hashlib.sha256(b'{"country_code":"NPL","lat":27.7,"lon":85.3}').hexdigest()
        self.assertEqual(compute_hawk_hash(data), expected)

    def test_hash_ignores_key_order(self):
        self.assertEqual(
            compute_hawk_hash({"a": 1, "b": [1, 2], "c": None}),
            compute_hawk_hash({"c": None, "b": [1, 2], "a": 1}),
        )

    def test_hash_serializes_dates_as_iso_strings(self):
        self.assertEqual(
            compute_hawk_hash({"start_date": datetime.date(2024, 1, 2)}),
            compute_hawk_hash({"start_date": "2024-01-02"}),
        )

    def test_hash_changes_with_value(self):
        self.assertNotEqual(compute_hawk_hash({"lat": 1.0}), compute_hawk_hash({"lat": 1.5}))


class TestFillPcodeInput(SimpleTestCase):
    def test_valid(self):
        self.assertEqual(
            fill_pcode_input(27.7, 85.3, "npl"),
            {"lat": 27.7, "lon": 85.3, "country_code": "NPL"},
        )

    def test_bounds_are_inclusive(self):
        self.assertIsNotNone(fill_pcode_input(-90, -180, "NPL"))
        self.assertIsNotNone(fill_pcode_input(90, 180, "NPL"))

    def test_invalid(self):
        cases = [
            (None, 85.3, "NPL"),
            (27.7, None, "NPL"),
            (90.1, 85.3, "NPL"),
            (-90.1, 85.3, "NPL"),
            (27.7, 180.5, "NPL"),
            (27.7, -180.5, "NPL"),
            (math.nan, 85.3, "NPL"),
            (27.7, math.inf, "NPL"),
            (True, 85.3, "NPL"),
            (27.7, 85.3, None),
            (27.7, 85.3, ""),
            (27.7, 85.3, "NP"),
            (27.7, 85.3, "NEPAL"),
        ]
        for lat, lon, iso3 in cases:
            with self.subTest(lat=lat, lon=lon, iso3=iso3):
                self.assertIsNone(fill_pcode_input(lat, lon, iso3))


class TestFillEventNarrativeInput(SimpleTestCase):
    def _input(self, **kwargs):
        data = dict(
            name="Flood",
            start_date=datetime.date(2024, 1, 2),
            end_date=datetime.date(2024, 2, 3),
            countries_iso3=["npl", "BGD"],
            cause="disaster",
            event_narrative="Narrative",
        )
        data.update(kwargs)
        return fill_event_narrative_input(**data)

    def test_valid(self):
        self.assertEqual(
            self._input(),
            {
                "name": "Flood",
                "start_date": "2024-01-02",
                "end_date": "2024-02-03",
                "countries": ["BGD", "NPL"],
                "cause": "disaster",
                "event_narrative": "Narrative",
            },
        )

    def test_blank_narrative_is_null(self):
        self.assertIsNone(self._input(event_narrative=None)["event_narrative"])
        self.assertIsNone(self._input(event_narrative="  ")["event_narrative"])

    def test_duplicate_countries_are_collapsed(self):
        self.assertEqual(self._input(countries_iso3=["NPL", "npl"])["countries"], ["NPL"])

    def test_invalid(self):
        cases = [
            dict(name=None),
            dict(name="  "),
            dict(start_date=None),
            dict(end_date=None),
            dict(countries_iso3=[]),
            dict(countries_iso3=["NPL", None]),
            dict(countries_iso3=["NPL", "NP"]),
            dict(cause=None),
            dict(cause=""),
        ]
        for kwargs in cases:
            with self.subTest(**kwargs):
                self.assertIsNone(self._input(**kwargs))


class TestJobRegistry(HelixTestCase):
    def setUp(self):
        self.nepal = CountryFactory.create(iso2="NP", iso3="NPL")
        self.bangladesh = CountryFactory.create(iso2="BD", iso3="BGD")

    def test_registry(self):
        self.assertEqual(set(HAWK_JOBS), {FILL_PCODE, FILL_EVENT_NARRATIVE})
        self.assertEqual(get_job_for_model(FigureLocation).name, FILL_PCODE)
        self.assertEqual(get_job_for_model(Event).name, FILL_EVENT_NARRATIVE)
        self.assertEqual(
            HAWK_JOBS[FILL_PCODE].output_fields,
            ("pcode", "pcode_source", "pcode_accuracy"),
        )
        self.assertEqual(HAWK_JOBS[FILL_EVENT_NARRATIVE].output_fields, ("event_narrative_hawk",))

    def test_location_input_uses_iso3_of_country_code(self):
        location = FigureLocationFactory.create(lat=27.7, lon=85.3, country_code="np")
        self.assertEqual(
            HAWK_JOBS[FILL_PCODE].build_input(location),
            {"lat": 27.7, "lon": 85.3, "country_code": "NPL"},
        )

    def test_location_input_without_known_country_is_none(self):
        location = FigureLocationFactory.create(lat=27.7, lon=85.3, country_code="ZZ")
        self.assertIsNone(HAWK_JOBS[FILL_PCODE].build_input(location))
        location = FigureLocationFactory.create(lat=27.7, lon=85.3, country_code=None)
        self.assertIsNone(HAWK_JOBS[FILL_PCODE].build_input(location))

    def test_event_input(self):
        event = EventFactory.create(
            name="Flood",
            event_type=Crisis.CRISIS_TYPE.DISASTER.value,
            start_date=datetime.date(2024, 1, 2),
            end_date=datetime.date(2024, 2, 3),
            event_narrative="Narrative",
            countries=[self.nepal, self.bangladesh],
        )
        self.assertEqual(
            HAWK_JOBS[FILL_EVENT_NARRATIVE].build_input(event),
            {
                "name": "Flood",
                "start_date": "2024-01-02",
                "end_date": "2024-02-03",
                "countries": ["BGD", "NPL"],
                "cause": "disaster",
                "event_narrative": "Narrative",
            },
        )

    def test_iter_inputs_matches_build_input(self):
        locations = [
            FigureLocationFactory.create(lat=27.7, lon=85.3, country_code="NP"),
            FigureLocationFactory.create(lat=23.7, lon=90.4, country_code="bd"),
            FigureLocationFactory.create(lat=127.7, lon=85.3, country_code="NP"),
        ]
        events = [
            EventFactory.create(name="A", countries=[self.nepal, self.bangladesh]),
            EventFactory.create(name="B", countries=[self.nepal]),
            EventFactory.create(name="C"),
        ]
        for job, instances in [
            (HAWK_JOBS[FILL_PCODE], locations),
            (HAWK_JOBS[FILL_EVENT_NARRATIVE], events),
        ]:
            qs = job.model.objects.filter(pk__in=[instance.pk for instance in instances])
            rows = {pk: data for pk, _, data in job.iter_inputs(qs, chunk_size=2)}
            for instance in instances:
                with self.subTest(job=job.name, pk=instance.pk):
                    self.assertEqual(rows[instance.pk], job.build_input(instance))
