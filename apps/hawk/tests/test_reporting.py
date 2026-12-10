from unittest import mock

import sentry_sdk
import sentry_sdk.transport
from django.core.cache import cache
from django.test import SimpleTestCase, override_settings

from apps.hawk.reporting import hawk_report

LOCMEM_CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "hawk-reporting"}}


@override_settings(CACHES=LOCMEM_CACHES, HAWK_SENTRY_COOLDOWN_MINUTES=60)
class TestHawkReport(SimpleTestCase):
    def setUp(self):
        cache.clear()
        patcher = mock.patch("apps.hawk.reporting.sentry_sdk.capture_message")
        self.capture_message = patcher.start()
        self.addCleanup(patcher.stop)

    def test_sends_to_sentry_with_fixed_fingerprint(self):
        with self.assertLogs("apps.hawk.reporting", level="WARNING") as logs:
            hawk_report("push:fill_pcode:500", "Hawk fill_pcode push failed", extra={"status_code": 500})

        self.capture_message.assert_called_once_with(
            "Hawk fill_pcode push failed",
            level="error",
            fingerprint=["hawk", "push:fill_pcode:500"],
            extras={"status_code": 500},
        )
        self.assertIn("Hawk fill_pcode push failed", logs.output[0])

    def test_level_is_passed_through(self):
        hawk_report("request_limit:fill_pcode", "over limit", level="warning")
        self.assertEqual(self.capture_message.call_args.kwargs["level"], "warning")
        self.assertEqual(self.capture_message.call_args.kwargs["extras"], {})

    def test_repeat_within_cooldown_only_logs(self):
        hawk_report("push:fill_pcode:500", "first")
        with self.assertLogs("apps.hawk.reporting", level="WARNING") as logs:
            hawk_report("push:fill_pcode:500", "second")

        self.capture_message.assert_called_once()
        self.assertIn("second", logs.output[0])

    def test_cooldown_is_per_key(self):
        hawk_report("push:fill_pcode:500", "a")
        hawk_report("push:fill_pcode:422", "b")
        self.assertEqual(self.capture_message.call_count, 2)

    def test_cooldown_key_and_timeout(self):
        with mock.patch("apps.hawk.reporting.cache.add", return_value=True) as add:
            hawk_report("push:fill_pcode:500", "a")
        add.assert_called_once_with("hawk:sentry:push:fill_pcode:500", 1, 60 * 60)

    def test_sends_again_after_cooldown(self):
        hawk_report("push:fill_pcode:500", "first")
        cache.delete("hawk:sentry:push:fill_pcode:500")
        hawk_report("push:fill_pcode:500", "second")
        self.assertEqual(self.capture_message.call_count, 2)

    def test_cache_failure_still_sends_and_logs(self):
        with mock.patch("apps.hawk.reporting.cache.add", side_effect=ConnectionError("redis down")):
            with self.assertLogs("apps.hawk.reporting", level="WARNING") as logs:
                hawk_report("push:fill_pcode:500", "Hawk fill_pcode push failed")

        self.capture_message.assert_called_once()
        self.assertTrue(any("Hawk fill_pcode push failed" in line for line in logs.output))

    def test_sentry_failure_does_not_raise(self):
        self.capture_message.side_effect = RuntimeError("sentry down")
        with self.assertLogs("apps.hawk.reporting", level="WARNING"):
            hawk_report("push:fill_pcode:500", "Hawk fill_pcode push failed")


class EnvelopeRecorder(sentry_sdk.transport.Transport):
    def __init__(self, options=None):
        super().__init__(options)
        self.events = []

    def capture_envelope(self, envelope):
        event = envelope.get_event()
        if event is not None:
            self.events.append(event)


@override_settings(CACHES=LOCMEM_CACHES, HAWK_SENTRY_COOLDOWN_MINUTES=60)
class TestHawkReportSentryEvent(SimpleTestCase):
    def setUp(self):
        cache.clear()

    def test_event_carries_level_fingerprint_and_extra(self):
        transport = EnvelopeRecorder()
        with sentry_sdk.isolation_scope() as scope:
            scope.set_client(sentry_sdk.Client(dsn="https://key@sentry.example.com/1", transport=transport))
            hawk_report("request_limit:fill_pcode", "over limit", level="warning", extra={"total": 3})

        [event] = transport.events
        self.assertEqual(event["message"], "over limit")
        self.assertEqual(event["level"], "warning")
        self.assertEqual(event["fingerprint"], ["hawk", "request_limit:fill_pcode"])
        self.assertEqual(event["extra"]["total"], 3)
