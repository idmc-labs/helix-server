import datetime
from unittest import mock

import httpx
from celery.schedules import crontab
from django.core.cache import cache
from django.db import connection
from django.test import SimpleTestCase, override_settings
from django.utils import timezone

from apps.entry.models import FigureLocation
from apps.event.models import Event
from apps.hawk import tasks
from apps.hawk.jobs import FILL_EVENT_NARRATIVE, FILL_PCODE
from apps.hawk.tests.mock_hawk import (
    BASE_URL,
    TOKEN,
    FakeHawk,
    HawkEntitiesMixin,
    accepted,
    raise_,
    respond,
    validation_errors,
)
from apps.hawk.tests.test_reporting import LOCMEM_CACHES
from helix import redis
from helix.celery import app as celery_app
from utils.tests import HelixTestCase

NOW = timezone.now()


@override_settings(
    CACHES=LOCMEM_CACHES,
    HAWK_INTEGRATION_ENABLED=True,
    HAWK_API_URL=BASE_URL,
    HAWK_API_TOKEN=TOKEN,
    HAWK_SWEEP_BATCH_SIZE_FILL_PCODE=1000,
    HAWK_SWEEP_BATCH_SIZE_FILL_EVENT_NARRATIVE=100,
    HAWK_SWEEP_MAX_BATCHES=10,
    HAWK_RESEND_THRESHOLD_MINUTES=360,
    HAWK_ALERT_REQUEST_COUNT_LIMIT=5,
    HAWK_SENTRY_COOLDOWN_MINUTES=60,
)
class SweepTestCase(HawkEntitiesMixin, HelixTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        patcher = mock.patch("apps.hawk.reporting.sentry_sdk.capture_message")
        self.capture_message = patcher.start()
        self.addCleanup(patcher.stop)

    def sweep(self, hawk):
        with mock.patch("apps.hawk.tasks.get_hawk_client", side_effect=hawk.client):
            return tasks.run_sweep()

    def set_last_sent(self, instance, minutes_ago):
        type(instance).objects.filter(pk=instance.pk).update(
            hawk_last_sent=timezone.now() - datetime.timedelta(minutes=minutes_ago)
        )

    def reports(self):
        return [(c.args[0], c.kwargs["fingerprint"][1], c.kwargs) for c in self.capture_message.call_args_list]


class TestSweepEligibility(SweepTestCase):
    @override_settings(HAWK_SWEEP_BATCH_SIZE_FILL_PCODE=1)
    def test_order_and_exclusions(self):
        old = self.create_location()
        self.set_last_sent(old, 600)
        older = self.create_location()
        self.set_last_sent(older, 900)
        never_a = self.create_location()
        never_b = self.create_location()
        recent = self.create_location()
        self.set_last_sent(recent, 300)
        unflagged = self.create_location()
        FigureLocation.objects.filter(pk=unflagged.pk).update(hawk_processing_needed=False)
        null_hash = self.create_location()
        FigureLocation.objects.filter(pk=null_hash.pk).update(hawk_hash=None)
        hawk = FakeHawk()

        result = self.sweep(hawk)

        self.assertEqual(hawk.sent_ids(FILL_PCODE), [[never_a.pk], [never_b.pk], [older.pk], [old.pk]])
        self.assertEqual(result[FILL_PCODE], {"batches": 4, "sent": 4, "stopped": "done"})

    def test_sent_entities_are_not_resent_within_the_threshold(self):
        location = self.create_location()
        hawk = FakeHawk()

        self.sweep(hawk)
        self.sweep(hawk)

        self.assertEqual(hawk.sent_ids(FILL_PCODE), [[location.pk]])
        location.refresh_from_db()
        self.assertEqual(location.hawk_request_count, 1)

    @override_settings(HAWK_SWEEP_BATCH_SIZE_FILL_PCODE=2)
    def test_batches_until_empty(self):
        ids = [self.create_location().pk for _ in range(5)]
        events = [self.create_event().pk for _ in range(2)]
        hawk = FakeHawk()

        result = self.sweep(hawk)

        self.assertEqual(hawk.sent_ids(FILL_PCODE), [ids[0:2], ids[2:4], ids[4:5]])
        self.assertEqual(hawk.sent_ids(FILL_EVENT_NARRATIVE), [events])
        self.assertEqual(result[FILL_PCODE], {"batches": 3, "sent": 5, "stopped": "done"})
        self.assertEqual(
            set(FigureLocation.objects.filter(pk__in=ids).values_list("hawk_request_count", flat=True)),
            {1},
        )

    @override_settings(HAWK_SWEEP_BATCH_SIZE_FILL_PCODE=1, HAWK_SWEEP_MAX_BATCHES=2)
    def test_max_batches(self):
        ids = [self.create_location().pk for _ in range(3)]
        hawk = FakeHawk()

        result = self.sweep(hawk)

        self.assertEqual(hawk.sent_ids(FILL_PCODE), [[ids[0]], [ids[1]]])
        self.assertEqual(result[FILL_PCODE], {"batches": 2, "sent": 2, "stopped": "max_batches"})

    def test_keeps_modified_at(self):
        event = self.create_event()
        past = timezone.now() - datetime.timedelta(days=10)
        Event.objects.filter(pk=event.pk).update(modified_at=past)

        self.sweep(FakeHawk())

        event.refresh_from_db()
        self.assertEqual(event.modified_at, past)
        self.assertEqual(event.hawk_request_count, 1)

    @override_settings(HAWK_INTEGRATION_ENABLED=False)
    def test_disabled_while_integration_is_disabled(self):
        self.create_location()
        with mock.patch("apps.hawk.tasks.push_entities") as push_entities:
            self.assertEqual(tasks.run_sweep(), {})
            tasks.sweep_hawk()
        push_entities.assert_not_called()


class TestSweepFailures(SweepTestCase):
    def test_queue_full_stops_the_job_without_sentry(self):
        location = self.create_location()
        event = self.create_event()
        hawk = FakeHawk(**{FILL_PCODE: [respond(429)]})

        with self.assertLogs("apps.hawk.tasks", level="INFO") as logs:
            result = self.sweep(hawk)

        self.assertEqual(result[FILL_PCODE], {"batches": 1, "sent": 0, "stopped": "queue_full"})
        self.assertEqual(len(hawk.bodies[FILL_PCODE]), 1)
        location.refresh_from_db()
        self.assertEqual((location.hawk_request_count, location.hawk_last_sent), (0, None))
        self.assertEqual(hawk.sent_ids(FILL_EVENT_NARRATIVE), [[event.pk]])
        self.capture_message.assert_not_called()
        self.assertTrue(any("queue is full" in line for line in logs.output))

    def test_errors_report_once_and_stop_the_job(self):
        cases = [
            (respond(422), "push:fill_pcode:422"),
            (respond(500, {"detail": "boom"}), "push:fill_pcode:500"),
            (raise_(httpx.ReadTimeout("slow")), "push:fill_pcode:timeout"),
            (raise_(httpx.ConnectError("refused")), "push:fill_pcode:transport_error"),
        ]
        for responder, key in cases:
            with self.subTest(key=key):
                cache.clear()
                self.capture_message.reset_mock()
                FigureLocation.objects.update(hawk_processing_needed=False)
                Event.objects.update(hawk_processing_needed=False)
                location = self.create_location()
                event = self.create_event()
                hawk = FakeHawk(**{FILL_PCODE: [responder]})

                result = self.sweep(hawk)

                self.assertEqual(result[FILL_PCODE], {"batches": 1, "sent": 0, "stopped": "error"})
                self.assertEqual(len(hawk.bodies[FILL_PCODE]), 1)
                location.refresh_from_db()
                self.assertEqual((location.hawk_request_count, location.hawk_last_sent), (0, None))
                # The other job still runs.
                self.assertEqual(hawk.sent_ids(FILL_EVENT_NARRATIVE), [[event.pk]])
                [(message, fingerprint_key, kwargs)] = self.reports()
                self.assertEqual(fingerprint_key, key)
                self.assertEqual(kwargs["level"], "error")
                self.assertEqual(kwargs["extras"]["job"], FILL_PCODE)
                self.assertIn("detail", kwargs["extras"])

    def test_error_body_excerpt_is_reported(self):
        self.create_location()
        self.sweep(FakeHawk(**{FILL_PCODE: [respond(500, {"detail": "boom"})]}))
        [(message, key, kwargs)] = self.reports()
        self.assertEqual(kwargs["extras"]["status_code"], 500)
        self.assertIn("boom", kwargs["extras"]["detail"])
        self.assertIn(FILL_PCODE, message)

    def test_repeated_error_within_cooldown_reports_once(self):
        self.create_location()
        hawk = FakeHawk(**{FILL_PCODE: [respond(500)]})

        self.sweep(hawk)
        self.sweep(hawk)

        self.assertEqual(len(hawk.bodies[FILL_PCODE]), 2)
        self.assertEqual(self.capture_message.call_count, 1)

    def test_exception_in_one_job_does_not_stop_the_other(self):
        self.create_location()
        event = self.create_event()
        hawk = FakeHawk()
        real_push = tasks.push_entities

        def push(job, ids, **kwargs):
            if job == FILL_PCODE:
                raise ValueError("bad row")
            return real_push(job, ids, **kwargs)

        with mock.patch("apps.hawk.tasks.push_entities", side_effect=push):
            result = self.sweep(hawk)

        self.assertEqual(result[FILL_PCODE], {"batches": 0, "sent": 0, "stopped": "exception"})
        self.assertEqual(hawk.sent_ids(FILL_EVENT_NARRATIVE), [[event.pk]])
        [(message, key, kwargs)] = self.reports()
        self.assertEqual(key, "sweep_exception:fill_pcode:ValueError")
        self.assertIn("bad row", kwargs["extras"]["traceback"])

    def test_validation_error_is_reported_as_exception(self):
        self.create_location()

        def push(job, ids, **kwargs):
            return real_push(job, ids, queue="priority", **kwargs)

        real_push = tasks.push_entities
        with mock.patch("apps.hawk.tasks.push_entities", side_effect=push):
            result = self.sweep(FakeHawk())

        self.assertEqual(result[FILL_PCODE]["stopped"], "exception")
        self.assertIn("sweep_exception:fill_pcode:ValidationError", [key for _, key, _ in self.reports()])


class TestSweepValidationErrors(SweepTestCase):
    def assert_rejected(self, pks, request_count=1):
        for location in FigureLocation.objects.filter(pk__in=pks):
            self.assertEqual(location.hawk_request_count, request_count)
            self.assertIsNotNone(location.hawk_last_sent)
            self.assertTrue(location.hawk_processing_needed)

    def test_offending_entity_is_set_aside_and_the_rest_resent(self):
        ids = [self.create_location().pk for _ in range(5)]
        hawk = FakeHawk(
            **{
                FILL_PCODE: [
                    respond(422, validation_errors((["body", "entities", 3, "input", "lat"], "Input should be valid"))),
                    accepted,
                ]
            }
        )

        result = self.sweep(hawk)

        rest = ids[:3] + ids[4:]
        self.assertEqual(hawk.sent_ids(FILL_PCODE), [ids, rest])
        self.assertEqual(result[FILL_PCODE], {"batches": 2, "sent": 4, "stopped": "done"})
        self.assert_rejected(ids)
        [(message, key, kwargs)] = self.reports()
        self.assertEqual(key, "push:fill_pcode:422")
        self.assertIn(FILL_PCODE, message)
        self.assertEqual(kwargs["extras"]["entities"], [[ids[3], ["input.lat: Input should be valid"]]])
        self.assertEqual(kwargs["extras"]["total"], 1)

    def test_offender_messages_are_truncated(self):
        location = self.create_location()
        hawk = FakeHawk(**{FILL_PCODE: [respond(422, validation_errors((["body", "entities", 0], "x" * 1000)))]})

        self.sweep(hawk)

        [(message, key, kwargs)] = self.reports()
        [[pk, [msg]]] = kwargs["extras"]["entities"]
        self.assertEqual(pk, location.pk)
        self.assertLessEqual(len(msg), tasks.MAX_EXCEPTION_MESSAGE_LENGTH + 3)

    def test_422_without_an_entity_index_stops_the_job(self):
        locations = [self.create_location() for _ in range(2)]
        for loc in [["body", "entities"], ["body", "queue"], ["body", "entities", "x"], ["query", "entities", 0]]:
            with self.subTest(loc=loc):
                cache.clear()
                self.capture_message.reset_mock()
                hawk = FakeHawk(**{FILL_PCODE: [respond(422, validation_errors((loc, "bad")))]})

                result = self.sweep(hawk)

                self.assertEqual(result[FILL_PCODE], {"batches": 1, "sent": 0, "stopped": "error"})
                for location in locations:
                    location.refresh_from_db()
                    self.assertEqual((location.hawk_request_count, location.hawk_last_sent), (0, None))
                [(message, key, kwargs)] = self.reports()
                self.assertEqual(key, "push:fill_pcode:422")
                self.assertIn("bad", kwargs["extras"]["detail"])

    def test_retry_422_without_a_new_offender_stops_the_job(self):
        ids = [self.create_location().pk for _ in range(3)]
        hawk = FakeHawk(
            **{
                FILL_PCODE: [
                    respond(422, validation_errors((["body", "entities", 0], "bad"))),
                    # Out of range for the retried batch of two.
                    respond(422, validation_errors((["body", "entities", 2], "bad"))),
                ]
            }
        )

        result = self.sweep(hawk)

        self.assertEqual(hawk.sent_ids(FILL_PCODE), [ids, ids[1:]])
        self.assertEqual(result[FILL_PCODE], {"batches": 2, "sent": 0, "stopped": "error"})
        self.assert_rejected(ids[:1])
        for location in FigureLocation.objects.filter(pk__in=ids[1:]):
            self.assertEqual((location.hawk_request_count, location.hawk_last_sent), (0, None))

    def test_repeated_422_terminates(self):
        ids = [self.create_location().pk for _ in range(3)]
        hawk = FakeHawk(**{FILL_PCODE: [respond(422, validation_errors((["body", "entities", 0], "bad")))]})

        result = self.sweep(hawk)

        self.assertEqual(hawk.sent_ids(FILL_PCODE), [ids, ids[1:], ids[2:]])
        self.assertEqual(result[FILL_PCODE], {"batches": 3, "sent": 0, "stopped": "done"})
        self.assert_rejected(ids)
        # Repeats within the cooldown are only logged.
        self.assertEqual([key for _, key, _ in self.reports()], ["push:fill_pcode:422"])

    @override_settings(HAWK_SWEEP_MAX_BATCHES=2)
    def test_retries_count_toward_max_batches(self):
        ids = [self.create_location().pk for _ in range(3)]
        hawk = FakeHawk(**{FILL_PCODE: [respond(422, validation_errors((["body", "entities", 0], "bad")))]})

        result = self.sweep(hawk)

        self.assertEqual(hawk.sent_ids(FILL_PCODE), [ids, ids[1:]])
        self.assertEqual(result[FILL_PCODE], {"batches": 2, "sent": 0, "stopped": "max_batches"})

    def test_over_limit_offender_is_named_in_the_alert(self):
        location = self.create_location()
        FigureLocation.objects.filter(pk=location.pk).update(hawk_request_count=5)
        hawk = FakeHawk(**{FILL_PCODE: [respond(422, validation_errors((["body", "entities", 0], "bad")))]})

        self.sweep(hawk)

        alerts = [kwargs for _, key, kwargs in self.reports() if key == "request_limit:fill_pcode"]
        [alert] = alerts
        self.assertEqual([row[0] for row in alert["extras"]["entities"]], [location.pk])


class TestSweepIndex(HawkEntitiesMixin, HelixTestCase):
    """The sweep's eligibility query reads the partial sweep index in its order, without a sort."""

    def plan(self, queryset):
        sql, params = queryset.query.sql_with_params()
        with connection.cursor() as cursor:
            # The test tables are tiny; without these the planner prefers a seq or bitmap scan and a sort.
            cursor.execute("SET LOCAL enable_seqscan = off")
            cursor.execute("SET LOCAL enable_bitmapscan = off")
            cursor.execute(f"EXPLAIN {sql}", params)
            return "\n".join(row[0] for row in cursor.fetchall())

    def test_eligible_queryset_uses_the_sweep_index(self):
        for _ in range(3):
            self.create_location()
            self.create_event()
        cases = [
            (FILL_PCODE, "entry_figloc_hawk_sweep_idx"),
            (FILL_EVENT_NARRATIVE, "event_event_hawk_sweep_idx"),
        ]
        for job, index_name in cases:
            with self.subTest(job=job):
                plan = self.plan(tasks.eligible_queryset(job).values_list("pk", flat=True)[:100])
                self.assertIn(f"Index Only Scan using {index_name}", plan)
                self.assertNotIn("Sort", plan)


class TestSweepLock(SweepTestCase):
    def test_overlapping_sweep_does_nothing(self):
        self.create_location()
        hawk = FakeHawk()
        lock = redis.get_lock(tasks.SWEEP_LOCK_KEY, tasks.SWEEP_LOCK_TIMEOUT)
        assert lock.acquire(blocking=False)
        try:
            result = self.sweep(hawk)
        finally:
            lock.release()

        self.assertIs(result, False)
        self.assertEqual(hawk.bodies[FILL_PCODE], [])

    def test_lock_is_released_after_a_sweep(self):
        self.sweep(FakeHawk())
        lock = redis.get_lock(tasks.SWEEP_LOCK_KEY, tasks.SWEEP_LOCK_TIMEOUT)
        self.assertTrue(lock.acquire(blocking=False))
        lock.release()


class TestSweepAlert(SweepTestCase):
    def test_reports_flagged_entities_over_the_limit(self):
        over = [self.create_location() for _ in range(3)]
        for count, location in zip([6, 9, 7], over):
            FigureLocation.objects.filter(pk=location.pk).update(hawk_request_count=count, hawk_last_sent=NOW)
        at_limit = self.create_location()
        FigureLocation.objects.filter(pk=at_limit.pk).update(hawk_request_count=5, hawk_last_sent=NOW)
        unflagged = self.create_location()
        FigureLocation.objects.filter(pk=unflagged.pk).update(hawk_request_count=50, hawk_processing_needed=False)

        self.sweep(FakeHawk())

        [(message, key, kwargs)] = self.reports()
        self.assertEqual(key, "request_limit:fill_pcode")
        self.assertEqual(message, "Hawk fill_pcode: 3 entities over request limit")
        self.assertEqual(kwargs["level"], "warning")
        self.assertEqual(kwargs["extras"]["total"], 3)
        self.assertEqual(
            kwargs["extras"]["entities"],
            [
                [over[1].pk, 9, NOW.isoformat()],
                [over[2].pk, 7, NOW.isoformat()],
                [over[0].pk, 6, NOW.isoformat()],
            ],
        )

    def test_lists_the_first_100(self):
        ids = [self.create_location().pk for _ in range(101)]
        FigureLocation.objects.filter(pk__in=ids).update(hawk_request_count=6, hawk_last_sent=NOW)

        self.sweep(FakeHawk())

        [(message, key, kwargs)] = self.reports()
        self.assertEqual(kwargs["extras"]["total"], 101)
        self.assertEqual(len(kwargs["extras"]["entities"]), 100)
        self.assertEqual([row[0] for row in kwargs["extras"]["entities"]], ids[:100])

    def test_alert_within_cooldown_only_logs(self):
        location = self.create_location()
        FigureLocation.objects.filter(pk=location.pk).update(hawk_request_count=6, hawk_last_sent=NOW)

        self.sweep(FakeHawk())
        with self.assertLogs("apps.hawk.reporting", level="WARNING"):
            self.sweep(FakeHawk())

        self.assertEqual(self.capture_message.call_count, 1)

    def test_no_alert_under_the_limit(self):
        self.create_location()
        self.sweep(FakeHawk())
        self.sweep(FakeHawk(**{FILL_PCODE: [accepted]}))
        self.capture_message.assert_not_called()


class TestSweepBeatEntry(SimpleTestCase):
    def test_registered_every_10_minutes(self):
        entry = celery_app.conf.beat_schedule["sweep-hawk"]
        self.assertEqual(entry["task"], "apps.hawk.tasks.sweep_hawk")
        self.assertEqual(entry["schedule"], crontab(minute="*/10"))
        self.assertEqual(entry["options"], {"expire_seconds": 600})
        self.assertIn("apps.hawk.tasks.sweep_hawk", celery_app.tasks)
