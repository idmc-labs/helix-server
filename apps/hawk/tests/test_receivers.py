import datetime

from django.utils import timezone

from apps.crisis.models import Crisis
from apps.entry.models import FigureLocation
from apps.event.models import Event
from apps.hawk.jobs import (
    FILL_EVENT_NARRATIVE,
    FILL_PCODE,
    HAWK_JOBS,
    compute_hawk_hash,
    recompute_hawk_hash,
)
from utils.factories import CountryFactory, EventFactory, FigureLocationFactory
from utils.tests import HelixTestCase

PAST = timezone.make_aware(datetime.datetime(2020, 1, 1))


class HawkStateMixin:
    def assertHawkState(self, instance, needed, hash_):
        row = type(instance).objects.values("hawk_processing_needed", "hawk_hash").get(pk=instance.pk)
        self.assertEqual(row, {"hawk_processing_needed": needed, "hawk_hash": hash_})

    def mark_processed(self, instance):
        type(instance).objects.filter(pk=instance.pk).update(hawk_processing_needed=False)
        instance.hawk_processing_needed = False


class TestFigureLocationHawkHash(HawkStateMixin, HelixTestCase):
    def setUp(self):
        CountryFactory.create(iso2="NP", iso3="NPL")
        CountryFactory.create(iso2="BD", iso3="BGD")
        self.job = HAWK_JOBS[FILL_PCODE]

    def _location(self, **kwargs):
        data = dict(lat=27.7, lon=85.3, country_code="NP")
        data.update(kwargs)
        return FigureLocationFactory.create(**data)

    def _hash(self, lat, lon, iso3):
        return compute_hawk_hash({"lat": lat, "lon": lon, "country_code": iso3})

    def test_create_with_valid_input_flags(self):
        location = self._location()
        self.assertHawkState(location, True, self._hash(27.7, 85.3, "NPL"))
        # The saved instance reflects the stored state.
        self.assertTrue(location.hawk_processing_needed)
        self.assertEqual(location.hawk_hash, self._hash(27.7, 85.3, "NPL"))

    def test_create_with_invalid_input_never_flags(self):
        for kwargs in [dict(lat=95), dict(lon=-181), dict(country_code="ZZ")]:
            with self.subTest(**kwargs):
                location = self._location(**kwargs)
                self.assertHawkState(location, False, None)

    def test_input_change_flags(self):
        location = self._location()
        self.mark_processed(location)
        for field, value, expected in [
            ("lat", 28.1, self._hash(28.1, 85.3, "NPL")),
            ("lon", 86.0, self._hash(28.1, 86.0, "NPL")),
            ("country_code", "BD", self._hash(28.1, 86.0, "BGD")),
        ]:
            with self.subTest(field=field):
                setattr(location, field, value)
                location.save()
                self.assertHawkState(location, True, expected)
                self.mark_processed(location)

    def test_non_input_change_does_not_flag(self):
        location = self._location()
        self.mark_processed(location)
        location.display_name = "Another name"
        location.pcode = "NP01"
        location.save()
        self.assertHawkState(location, False, self._hash(27.7, 85.3, "NPL"))

    def test_input_becoming_invalid_clears_hash_and_flag(self):
        location = self._location()
        location.lat = 120
        location.save()
        self.assertHawkState(location, False, None)

    def test_hawk_write_does_not_flag_or_touch_other_fields(self):
        location = self._location()
        hash_ = location.hawk_hash
        location = FigureLocation.objects.get(pk=location.pk)
        location.pcode = "NP-01"
        location.pcode_source = "OCHA_COD"
        location.pcode_accuracy = FigureLocation.PCODE_ACCURACY.ADM2
        location.hawk_processing_needed = False
        location.hawk_version = 3
        location.save(update_fields=["pcode", "pcode_source", "pcode_accuracy", "hawk_processing_needed", "hawk_version"])
        self.assertHawkState(location, False, hash_)
        location.refresh_from_db()
        self.assertEqual(location.hawk_version, 3)
        self.assertEqual(location.pcode, "NP-01")

    def test_recompute_after_queryset_update(self):
        location = self._location()
        self.mark_processed(location)
        FigureLocation.objects.filter(pk=location.pk).update(lat=10.5)
        self.assertHawkState(location, False, self._hash(27.7, 85.3, "NPL"))
        self.assertEqual(recompute_hawk_hash(FigureLocation.objects.filter(pk=location.pk)), 1)
        self.assertHawkState(location, True, self._hash(10.5, 85.3, "NPL"))
        # Unchanged input is a no-op.
        self.mark_processed(location)
        self.assertEqual(recompute_hawk_hash(FigureLocation.objects.filter(pk=location.pk)), 0)
        self.assertHawkState(location, False, self._hash(10.5, 85.3, "NPL"))

    def test_hash_change_restarts_the_push_count(self):
        location = self._location()
        FigureLocation.objects.filter(pk=location.pk).update(
            hawk_processing_needed=False, hawk_last_sent=PAST, hawk_request_count=4
        )
        FigureLocation.objects.filter(pk=location.pk).update(lat=28.1)
        self.assertEqual(recompute_hawk_hash(FigureLocation.objects.filter(pk=location.pk)), 1)
        row = FigureLocation.objects.values("hawk_processing_needed", "hawk_last_sent", "hawk_request_count").get(
            pk=location.pk
        )
        self.assertEqual(row, {"hawk_processing_needed": True, "hawk_last_sent": None, "hawk_request_count": 0})

    def test_save_refreshes_the_bookkeeping_on_the_instance(self):
        location = self._location()
        FigureLocation.objects.filter(pk=location.pk).update(hawk_last_sent=PAST, hawk_request_count=4)
        location = FigureLocation.objects.get(pk=location.pk)
        location.lat = 28.1
        location.save()
        self.assertTrue(location.hawk_processing_needed)
        self.assertIsNone(location.hawk_last_sent)
        self.assertEqual(location.hawk_request_count, 0)

    def test_hash_change_to_invalid_keeps_the_push_count(self):
        location = self._location()
        FigureLocation.objects.filter(pk=location.pk).update(hawk_last_sent=PAST, hawk_request_count=4)
        FigureLocation.objects.filter(pk=location.pk).update(lat=95)
        self.assertEqual(recompute_hawk_hash(FigureLocation.objects.filter(pk=location.pk)), 1)
        row = FigureLocation.objects.values("hawk_hash", "hawk_last_sent", "hawk_request_count").get(pk=location.pk)
        self.assertEqual(row, {"hawk_hash": None, "hawk_last_sent": PAST, "hawk_request_count": 4})

    def test_unchanged_hash_keeps_the_push_count(self):
        location = self._location()
        FigureLocation.objects.filter(pk=location.pk).update(hawk_last_sent=PAST, hawk_request_count=4)
        location.display_name = "Another name"
        location.save()
        row = FigureLocation.objects.values("hawk_last_sent", "hawk_request_count").get(pk=location.pk)
        self.assertEqual(row, {"hawk_last_sent": PAST, "hawk_request_count": 4})

    def test_recompute_in_chunks(self):
        locations = [self._location(lat=float(i)) for i in range(5)]
        FigureLocation.objects.update(hawk_hash=None, hawk_processing_needed=False)
        self.assertEqual(recompute_hawk_hash(FigureLocation.objects.all(), chunk_size=2), 5)
        for location in locations:
            self.assertHawkState(location, True, self._hash(location.lat, 85.3, "NPL"))


class TestEventHawkHash(HawkStateMixin, HelixTestCase):
    def setUp(self):
        self.nepal = CountryFactory.create(iso2="NP", iso3="NPL")
        self.bangladesh = CountryFactory.create(iso2="BD", iso3="BGD")
        self.job = HAWK_JOBS[FILL_EVENT_NARRATIVE]

    def _event(self, **kwargs):
        data = dict(
            name="Flood",
            event_type=Crisis.CRISIS_TYPE.DISASTER.value,
            start_date=datetime.date(2024, 1, 2),
            end_date=datetime.date(2024, 2, 3),
            event_narrative="Narrative",
            countries=[self.nepal],
        )
        data.update(kwargs)
        return EventFactory.create(**data)

    def _hash(self, event):
        return compute_hawk_hash(self.job.build_input(Event.objects.get(pk=event.pk)))

    def _set_modified_at(self, event):
        Event.objects.filter(pk=event.pk).update(modified_at=PAST)

    def _modified_at(self, event):
        return Event.objects.values_list("modified_at", flat=True).get(pk=event.pk)

    def test_create_with_countries_flags(self):
        event = self._event()
        self.assertIsNotNone(self._hash(event))
        self.assertHawkState(event, True, self._hash(event))

    def test_event_without_countries_is_never_flagged(self):
        event = self._event(countries=[])
        self.assertHawkState(event, False, None)
        event.name = "Renamed"
        event.save()
        self.assertHawkState(event, False, None)

    def test_input_change_flags(self):
        event = self._event()
        for field, value in [
            ("name", "Renamed"),
            ("start_date", datetime.date(2024, 1, 1)),
            ("end_date", datetime.date(2024, 3, 1)),
            ("event_type", Crisis.CRISIS_TYPE.CONFLICT.value),
            ("event_narrative", "Another narrative"),
        ]:
            with self.subTest(field=field):
                self.mark_processed(event)
                old_hash = Event.objects.get(pk=event.pk).hawk_hash
                setattr(event, field, value)
                event.save()
                new_hash = self._hash(event)
                self.assertNotEqual(old_hash, new_hash)
                self.assertHawkState(event, True, new_hash)

    def test_non_input_change_does_not_flag(self):
        event = self._event()
        self.mark_processed(event)
        hash_ = self._hash(event)
        event.ignore_qa = not event.ignore_qa
        event.glide_numbers = ["FL-2024-000001-NPL"]
        event.save()
        self.assertHawkState(event, False, hash_)

    def test_countries_change_flags(self):
        event = self._event()
        steps = [
            lambda: event.countries.add(self.bangladesh),
            lambda: event.countries.remove(self.nepal),
            lambda: event.countries.set([self.nepal, self.bangladesh]),
            lambda: self.bangladesh.events.remove(event),
            lambda: self.bangladesh.events.add(event),
        ]
        for i, step in enumerate(steps):
            with self.subTest(step=i):
                self.mark_processed(event)
                step()
                self.assertHawkState(event, True, self._hash(event))

    def test_countries_clear_makes_input_invalid(self):
        event = self._event()
        event.countries.clear()
        self.assertHawkState(event, False, None)
        event.countries.add(self.nepal)
        self.assertHawkState(event, True, self._hash(event))

    def test_reverse_countries_clear(self):
        event = self._event(countries=[self.nepal, self.bangladesh])
        self.mark_processed(event)
        self.bangladesh.events.clear()
        self.assertHawkState(event, True, self._hash(event))
        self.assertEqual(self.job.build_input(event)["countries"], ["NPL"])

    def test_hawk_write_does_not_flag_or_bump_modified_at(self):
        event = self._event()
        hash_ = self._hash(event)
        self._set_modified_at(event)
        event = Event.objects.get(pk=event.pk)
        event.event_narrative_hawk = "Hawk narrative"
        event.hawk_processing_needed = False
        event.hawk_version = 2
        event.save(update_fields=["event_narrative_hawk", "hawk_processing_needed", "hawk_version"])
        self.assertHawkState(event, False, hash_)
        self.assertEqual(self._modified_at(event), PAST)
        event.refresh_from_db()
        self.assertEqual(event.event_narrative_hawk, "Hawk narrative")
        self.assertEqual(event.hawk_version, 2)

    def test_signals_do_not_bump_modified_at(self):
        event = self._event()
        self.mark_processed(event)
        self._set_modified_at(event)
        event.countries.add(self.bangladesh)
        self.assertHawkState(event, True, self._hash(event))
        self.assertEqual(self._modified_at(event), PAST)

    def test_recompute_after_queryset_update(self):
        event = self._event()
        self.mark_processed(event)
        self._set_modified_at(event)
        Event.objects.filter(pk=event.pk).update(name="Bulk renamed")
        self.assertEqual(recompute_hawk_hash(Event.objects.filter(pk=event.pk)), 1)
        self.assertHawkState(event, True, self._hash(event))
        self.assertEqual(self._modified_at(event), PAST)
