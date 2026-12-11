import datetime

from django.utils import timezone

from apps.crisis.models import Crisis
from apps.entry.models import FigureLocation
from apps.event.models import Event
from apps.hawk.jobs import FILL_EVENT_NARRATIVE, HAWK_JOBS, compute_hawk_hash
from apps.hawk.models import HAWK_PROCESSING_FIELDS
from utils.factories import CountryFactory, EventFactory, FigureLocationFactory
from utils.tests import HelixTestCase

PAST = timezone.make_aware(datetime.datetime(2020, 1, 1))


class TestHawkOwnedFieldsOnFullSave(HelixTestCase):
    """A full save of a loaded row leaves the Hawk-owned columns as they are in the database."""

    def setUp(self):
        self.nepal = CountryFactory.create(iso2="NP", iso3="NPL")

    def _event(self):
        event = EventFactory.create(
            name="Flood",
            event_type=Crisis.CRISIS_TYPE.DISASTER.value,
            start_date=datetime.date(2024, 1, 2),
            end_date=datetime.date(2024, 2, 3),
            event_narrative="Narrative",
            countries=[self.nepal],
        )
        return Event.objects.get(pk=event.pk)

    def test_owned_fields(self):
        self.assertEqual(FigureLocation.hawk_owned_fields(), frozenset(HAWK_PROCESSING_FIELDS))
        self.assertEqual(Event.hawk_owned_fields(), frozenset(HAWK_PROCESSING_FIELDS) | {"event_narrative_hawk"})

    def test_event_save_keeps_a_concurrent_hawk_write(self):
        event = self._event()
        hawk_hash = event.hawk_hash
        Event.objects.filter(pk=event.pk).update(
            event_narrative_hawk="Hawk narrative",
            hawk_processing_needed=False,
            hawk_version=3,
            hawk_request_count=2,
            hawk_last_sent=PAST,
        )

        event.glide_numbers = ["FL-2024-000001-NPL"]
        event.save()

        row = Event.objects.values("glide_numbers", "event_narrative_hawk", *HAWK_PROCESSING_FIELDS).get(pk=event.pk)
        self.assertEqual(
            row,
            {
                "glide_numbers": ["FL-2024-000001-NPL"],
                "event_narrative_hawk": "Hawk narrative",
                "hawk_processing_needed": False,
                "hawk_hash": hawk_hash,
                "hawk_version": 3,
                "hawk_request_count": 2,
                "hawk_last_sent": PAST,
            },
        )

    def test_location_save_keeps_a_concurrent_hawk_write(self):
        location = FigureLocationFactory.create(lat=27.7, lon=85.3, country_code="NP")
        location = FigureLocation.objects.get(pk=location.pk)
        FigureLocation.objects.filter(pk=location.pk).update(pcode="NP0301", hawk_processing_needed=False, hawk_version=2)

        location.display_name = "Another name"
        location.save()

        location.refresh_from_db()
        self.assertEqual(location.display_name, "Another name")
        self.assertFalse(location.hawk_processing_needed)
        self.assertEqual(location.hawk_version, 2)
        # The pcode fields are user-editable, so a full save writes them.
        self.assertIsNone(location.pcode)

    def test_full_save_bumps_modified_at_and_flags_on_input_change(self):
        event = self._event()
        Event.objects.filter(pk=event.pk).update(hawk_processing_needed=False, modified_at=PAST)
        event = Event.objects.get(pk=event.pk)

        event.name = "Renamed"
        event.save()

        event.refresh_from_db()
        self.assertGreater(event.modified_at, PAST)
        self.assertTrue(event.hawk_processing_needed)
        self.assertEqual(event.hawk_hash, compute_hawk_hash(HAWK_JOBS[FILL_EVENT_NARRATIVE].build_input(event)))

    def test_create_writes_every_field(self):
        location = FigureLocationFactory.build(lat=27.7, lon=85.3, country_code="NP")
        location.hawk_version = 4
        location.save()
        self.assertEqual(FigureLocation.objects.get(pk=location.pk).hawk_version, 4)

    def test_deferred_fields_are_not_written(self):
        location = FigureLocationFactory.create(lat=27.7, lon=85.3, country_code="NP")
        location = FigureLocation.objects.only("id", "display_name").get(pk=location.pk)
        FigureLocation.objects.filter(pk=location.pk).update(lat=10.5)
        location.display_name = "Another name"
        location.save()
        self.assertEqual(FigureLocation.objects.get(pk=location.pk).lat, 10.5)


class TestHawkProcessingNeededIndex(HelixTestCase):
    def test_processing_needed_has_no_own_index(self):
        # The sweep reads the partial `*_hawk_sweep_idx` index instead.
        for model in (FigureLocation, Event):
            self.assertFalse(model._meta.get_field("hawk_processing_needed").db_index)
