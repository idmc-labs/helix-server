import csv
import datetime
import os
import tempfile
from uuid import uuid4

from django.core.management import call_command
from django.test import RequestFactory

from apps.crisis.models import Crisis
from apps.entry.models import Figure, FigureLocation
from apps.entry.serializers import FigureSerializer
from apps.event.models import Event
from apps.hawk.jobs import FILL_EVENT_NARRATIVE, FILL_PCODE, HAWK_JOBS, compute_hawk_hash
from apps.users.enums import USER_ROLE
from utils.factories import (
    CountryFactory,
    DisasterSubTypeFactory,
    EntryFactory,
    EventFactory,
    OrganizationFactory,
)
from utils.tests import HelixTestCase, create_user_with_role


class TestHawkHashBulkPaths(HelixTestCase):
    def setUp(self):
        self.nepal = CountryFactory.create(iso2="NP", iso3="NPL")

    def _event(self, **kwargs):
        data = dict(
            name="Flood",
            event_type=Crisis.CRISIS_TYPE.DISASTER.value,
            start_date=datetime.date(2024, 1, 2),
            end_date=datetime.date(2024, 2, 3),
            countries=[self.nepal],
        )
        data.update(kwargs)
        event = EventFactory.create(**data)
        Event.objects.filter(pk=event.pk).update(hawk_processing_needed=False)
        return event

    def _assert_flagged(self, event):
        event = Event.objects.get(pk=event.pk)
        self.assertTrue(event.hawk_processing_needed)
        self.assertEqual(
            event.hawk_hash,
            compute_hawk_hash(HAWK_JOBS[FILL_EVENT_NARRATIVE].build_input(event)),
        )

    def _write_csv(self, header, rows):
        handle, path = tempfile.mkstemp(suffix=".csv")
        with os.fdopen(handle, "w", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(header)
            writer.writerows(rows)
        self.addCleanup(os.unlink, path)
        return path

    def test_rename_events_command(self):
        event = self._event()
        call_command("rename_events", self._write_csv(["id", "new_name"], [[event.pk, "Renamed flood"]]))
        self.assertEqual(Event.objects.get(pk=event.pk).name, "Renamed flood")
        self._assert_flagged(event)

    def test_update_event_dates_command(self):
        event = self._event(old_id="old-1")
        call_command(
            "update_event_dates",
            self._write_csv(["old_id", "start_date", "end_date"], [["old-1", "2024-01-01", "2024-02-04"]]),
        )
        self.assertEqual(Event.objects.get(pk=event.pk).start_date, datetime.date(2024, 1, 1))
        self._assert_flagged(event)

    def test_cloned_event_starts_with_fresh_hawk_state(self):
        event = self._event()
        Event.objects.filter(pk=event.pk).update(
            hawk_request_count=4,
            hawk_version=2,
            event_narrative_hawk="Hawk narrative",
        )
        event.refresh_from_db()
        user = create_user_with_role(USER_ROLE.ADMIN.name)
        cloned = Event.objects.get(pk=event.clone_and_save_event(user).pk)
        self.assertEqual(cloned.hawk_request_count, 0)
        self.assertIsNone(cloned.hawk_version)
        self.assertIsNone(cloned.hawk_last_sent)
        self.assertIsNone(cloned.event_narrative_hawk)
        self._assert_flagged(cloned)

    def test_figure_create_flags_new_locations(self):
        class DummyFigureBulkManager:
            @staticmethod
            def add_event(_):
                return

        event = self._event()
        entry = EntryFactory.create()
        publisher = OrganizationFactory.create()
        location = dict(
            uuid=str(uuid4()),
            country=self.nepal.name,
            country_code="NP",
            display_name="Kathmandu",
            lat=27.7,
            lon=85.3,
            accuracy=FigureLocation.ACCURACY.ADM0.value,
            identifier=FigureLocation.IDENTIFIER.ORIGIN.value,
            geocoder=FigureLocation.GEOCODER.CUSTOM_SOURCE.value,
        )
        data = {
            "uuid": str(uuid4()),
            "quantifier": Figure.QUANTIFIER.MORE_THAN_OR_EQUAL.value,
            "reported": 10,
            "category": Figure.FIGURE_CATEGORY_TYPES.NEW_DISPLACEMENT.value,
            "country": str(self.nepal.id),
            "unit": Figure.UNIT.PERSON.value,
            "term": Figure.FIGURE_TERMS.EVACUATED.value,
            "role": Figure.ROLE.RECOMMENDED.value,
            "start_date": "2024-01-02",
            "end_date": "2024-01-30",
            "include_idu": False,
            "geo_locations": [location],
            "event": event.id,
            "figure_cause": Crisis.CRISIS_TYPE.DISASTER.value,
            "entry": entry.id,
            "calculation_logic": "test logic",
            "sources": [publisher.id],
            "disaster_sub_type": DisasterSubTypeFactory.create().id,
        }
        request = RequestFactory().get("/graphql")
        request.user = create_user_with_role(USER_ROLE.MONITORING_EXPERT.name)
        serializer = FigureSerializer(
            data=data,
            context={"request": request, "bulk_manager": DummyFigureBulkManager()},
        )
        self.assertTrue(serializer.is_valid(), serializer.errors)
        figure = serializer.save()
        location = figure.geo_locations.get()
        self.assertTrue(location.hawk_processing_needed)
        self.assertEqual(
            location.hawk_hash,
            compute_hawk_hash(HAWK_JOBS[FILL_PCODE].build_input(location)),
        )
