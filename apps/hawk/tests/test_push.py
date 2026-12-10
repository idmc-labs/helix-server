import datetime

import httpx
import pydantic
from django.test import SimpleTestCase, override_settings
from django.utils import timezone

from apps.entry.models import FigureLocation
from apps.event.models import Event
from apps.hawk.client.client import HawkClientError, PushOutcome, max_push_entities
from apps.hawk.jobs import FILL_EVENT_NARRATIVE, FILL_PCODE, compute_hawk_hash
from apps.hawk.push import batch_size, push_entities
from apps.hawk.tests.mock_hawk import FakeHawk, HawkEntitiesMixin, accepted, raise_, respond
from utils.tests import HelixTestCase

PAST = timezone.make_aware(datetime.datetime(2020, 1, 1))


class TestBatchSize(SimpleTestCase):
    def test_push_max_comes_from_the_schema(self):
        self.assertEqual(max_push_entities(FILL_PCODE), 1000)
        self.assertEqual(max_push_entities(FILL_EVENT_NARRATIVE), 100)

    @override_settings(HAWK_SWEEP_BATCH_SIZE_FILL_PCODE=250, HAWK_SWEEP_BATCH_SIZE_FILL_EVENT_NARRATIVE=20)
    def test_setting_per_job(self):
        self.assertEqual(batch_size(FILL_PCODE), 250)
        self.assertEqual(batch_size(FILL_EVENT_NARRATIVE), 20)

    @override_settings(HAWK_SWEEP_BATCH_SIZE_FILL_PCODE=5000, HAWK_SWEEP_BATCH_SIZE_FILL_EVENT_NARRATIVE=500)
    def test_clamped_to_push_max(self):
        self.assertEqual(batch_size(FILL_PCODE), 1000)
        self.assertEqual(batch_size(FILL_EVENT_NARRATIVE), 100)

    @override_settings(HAWK_SWEEP_BATCH_SIZE_FILL_PCODE=0)
    def test_at_least_one(self):
        self.assertEqual(batch_size(FILL_PCODE), 1)


class TestPushEntities(HawkEntitiesMixin, HelixTestCase):
    def test_payload(self):
        location = self.create_location()
        hawk = FakeHawk()

        summary = push_entities(FILL_PCODE, [location.pk], client=hawk.client())

        self.assertTrue(summary.ok)
        self.assertEqual(
            hawk.bodies[FILL_PCODE],
            [
                {
                    "entities": [
                        {
                            "id": location.pk,
                            "preconditions": {"hawk_hash": location.hawk_hash},
                            "input": {"lat": 27.7, "lon": 85.3, "country_code": "NPL"},
                        }
                    ],
                }
            ],
        )

    def test_event_payload(self):
        event = self.create_event()
        hawk = FakeHawk()

        push_entities(FILL_EVENT_NARRATIVE, [event.pk], client=hawk.client())

        [entity] = hawk.bodies[FILL_EVENT_NARRATIVE][0]["entities"]
        event.refresh_from_db()
        self.assertEqual(entity["id"], event.pk)
        self.assertEqual(entity["preconditions"], {"hawk_hash": event.hawk_hash})
        self.assertEqual(entity["input"]["name"], "Nepal floods")
        self.assertEqual(entity["input"]["countries"], ["NPL"])

    @override_settings(HAWK_SWEEP_BATCH_SIZE_FILL_PCODE=2)
    def test_splits_into_batches(self):
        ids = [self.create_location().pk for _ in range(5)]
        hawk = FakeHawk()

        summary = push_entities(FILL_PCODE, ids, client=hawk.client())

        self.assertEqual(hawk.sent_ids(FILL_PCODE), [ids[0:2], ids[2:4], ids[4:5]])
        self.assertEqual((summary.pushes, summary.sent, summary.skipped), (3, 5, 0))

    def test_accepted_updates_last_sent_and_count(self):
        location = self.create_location()
        other = self.create_location()
        FigureLocation.objects.filter(pk=location.pk).update(hawk_request_count=2, hawk_last_sent=PAST)

        push_entities(FILL_PCODE, [location.pk], client=FakeHawk().client())

        location.refresh_from_db()
        other.refresh_from_db()
        self.assertEqual(location.hawk_request_count, 3)
        self.assertGreater(location.hawk_last_sent, PAST)
        self.assertTrue(location.hawk_processing_needed)
        self.assertEqual((other.hawk_request_count, other.hawk_last_sent), (0, None))

    def test_accepted_keeps_modified_at(self):
        event = self.create_event()
        Event.objects.filter(pk=event.pk).update(modified_at=PAST)

        push_entities(FILL_EVENT_NARRATIVE, [event.pk], client=FakeHawk().client())

        event.refresh_from_db()
        self.assertEqual(event.modified_at, PAST)
        self.assertEqual(event.hawk_request_count, 1)

    @override_settings(HAWK_SWEEP_BATCH_SIZE_FILL_PCODE=1)
    def test_stops_at_first_failure(self):
        ids = [self.create_location().pk for _ in range(3)]
        hawk = FakeHawk(**{FILL_PCODE: [accepted, respond(500)]})

        summary = push_entities(FILL_PCODE, ids, client=hawk.client())

        self.assertFalse(summary.ok)
        self.assertEqual(summary.failure.outcome, PushOutcome.ERROR)
        self.assertEqual(summary.failure.status_code, 500)
        self.assertEqual(hawk.sent_ids(FILL_PCODE), [[ids[0]], [ids[1]]])
        counts = dict(FigureLocation.objects.filter(pk__in=ids).values_list("pk", "hawk_request_count"))
        self.assertEqual(counts, {ids[0]: 1, ids[1]: 0, ids[2]: 0})

    def test_failures_change_nothing(self):
        cases = [
            (respond(429), PushOutcome.QUEUE_FULL),
            (respond(422), PushOutcome.ERROR),
            (raise_(httpx.ReadTimeout("slow")), PushOutcome.TIMEOUT),
            (raise_(httpx.ConnectError("refused")), PushOutcome.TRANSPORT_ERROR),
        ]
        location = self.create_location()
        for responder, outcome in cases:
            with self.subTest(outcome=outcome):
                summary = push_entities(FILL_PCODE, [location.pk], client=FakeHawk(**{FILL_PCODE: [responder]}).client())
                self.assertEqual(summary.failure.outcome, outcome)
                location.refresh_from_db()
                self.assertEqual((location.hawk_request_count, location.hawk_last_sent), (0, None))

    def test_skips_entities_without_input(self):
        valid = self.create_location()
        invalid = self.create_location(lat=95)
        hawk = FakeHawk()

        summary = push_entities(FILL_PCODE, [valid.pk, invalid.pk, 0], client=hawk.client())

        self.assertEqual(hawk.sent_ids(FILL_PCODE), [[valid.pk]])
        self.assertEqual((summary.sent, summary.skipped), (1, 2))

    def test_nothing_to_send_makes_no_request(self):
        invalid = self.create_location(lat=95)
        hawk = FakeHawk()

        summary = push_entities(FILL_PCODE, [invalid.pk], client=hawk.client())

        self.assertTrue(summary.ok)
        self.assertEqual((summary.pushes, summary.skipped), (0, 1))
        self.assertEqual(hawk.bodies[FILL_PCODE], [])

    def test_stale_hash_is_recomputed_before_sending(self):
        location = self.create_location()
        FigureLocation.objects.filter(pk=location.pk).update(lat=10.5)
        hawk = FakeHawk()

        push_entities(FILL_PCODE, [location.pk], client=hawk.client())

        expected = compute_hawk_hash({"lat": 10.5, "lon": 85.3, "country_code": "NPL"})
        [entity] = hawk.bodies[FILL_PCODE][0]["entities"]
        self.assertEqual(entity["preconditions"], {"hawk_hash": expected})
        location.refresh_from_db()
        self.assertEqual(location.hawk_hash, expected)

    def test_entity_whose_input_became_invalid_is_unflagged(self):
        location = self.create_location()
        FigureLocation.objects.filter(pk=location.pk).update(lat=95)
        hawk = FakeHawk()

        summary = push_entities(FILL_PCODE, [location.pk], client=hawk.client())

        self.assertEqual(summary.skipped, 1)
        self.assertEqual(hawk.bodies[FILL_PCODE], [])
        location.refresh_from_db()
        self.assertEqual((location.hawk_hash, location.hawk_processing_needed), (None, False))

    def test_queue_not_allowed_by_the_job_raises(self):
        location = self.create_location()
        with self.assertRaises(pydantic.ValidationError):
            push_entities(FILL_PCODE, [location.pk], queue="priority", client=FakeHawk().client())

    @override_settings(HAWK_INTEGRATION_ENABLED=False)
    def test_disabled_hawk_raises(self):
        location = self.create_location()
        with self.assertRaisesMessage(HawkClientError, "HAWK_INTEGRATION_ENABLED is false"):
            push_entities(FILL_PCODE, [location.pk])
