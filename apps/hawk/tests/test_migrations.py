import datetime
import importlib
from types import SimpleNamespace

from django.apps import apps
from django.db import connection

from apps.crisis.models import Crisis
from apps.entry.models import FigureLocation
from apps.event.models import Event
from apps.hawk.jobs import FILL_EVENT_NARRATIVE, FILL_PCODE, HAWK_JOBS, compute_hawk_hash
from utils.factories import CountryFactory, EventFactory, FigureLocationFactory
from utils.tests import HelixTestCase

SCHEMA_EDITOR = SimpleNamespace(connection=connection, quote_name=connection.ops.quote_name)


class TestHawkHashBackfillMigrations(HelixTestCase):
    def setUp(self):
        self.nepal = CountryFactory.create(iso2="NP", iso3="NPL")
        self.bangladesh = CountryFactory.create(iso2="bd", iso3="bgd")

    def _run(self, module):
        importlib.import_module(module).backfill_hawk_hash(apps, SCHEMA_EDITOR)

    def test_figure_location_backfill(self):
        locations = [
            FigureLocationFactory.create(lat=27.7, lon=85.3, country_code="NP"),
            FigureLocationFactory.create(lat=-23, lon=90, country_code="BD"),
            FigureLocationFactory.create(lat=127.7, lon=85.3, country_code="NP"),
            FigureLocationFactory.create(lat=27.7, lon=85.3, country_code="ZZ"),
        ]
        FigureLocation.objects.update(hawk_hash=None, hawk_processing_needed=False)

        self._run("apps.entry.migrations.0123_backfill_figurelocation_hawk_hash")

        job = HAWK_JOBS[FILL_PCODE]
        for location in locations:
            location = FigureLocation.objects.get(pk=location.pk)
            data = job.build_input(location)
            with self.subTest(pk=location.pk):
                self.assertEqual(location.hawk_hash, data and compute_hawk_hash(data))
                self.assertFalse(location.hawk_processing_needed)
        self.assertEqual(FigureLocation.objects.filter(hawk_hash__isnull=False).count(), 2)

    def test_event_backfill(self):
        events = [
            EventFactory.create(
                name="Flood",
                event_type=Crisis.CRISIS_TYPE.DISASTER.value,
                start_date=datetime.date(2024, 1, 2),
                end_date=datetime.date(2024, 2, 3),
                event_narrative="Narrative",
                countries=[self.nepal, self.bangladesh],
            ),
            EventFactory.create(
                name="Conflict",
                event_type=Crisis.CRISIS_TYPE.CONFLICT.value,
                event_narrative=None,
                countries=[self.nepal],
            ),
            EventFactory.create(name="Other", event_type=Crisis.CRISIS_TYPE.OTHER.value, countries=[self.nepal]),
            EventFactory.create(name="No countries"),
        ]
        Event.objects.update(hawk_hash=None, hawk_processing_needed=False)

        self._run("apps.event.migrations.0039_backfill_event_hawk_hash")

        job = HAWK_JOBS[FILL_EVENT_NARRATIVE]
        for event in events:
            event = Event.objects.get(pk=event.pk)
            data = job.build_input(event)
            with self.subTest(name=event.name):
                self.assertEqual(event.hawk_hash, data and compute_hawk_hash(data))
                self.assertFalse(event.hawk_processing_needed)
        self.assertEqual(Event.objects.filter(hawk_hash__isnull=False).count(), 3)
