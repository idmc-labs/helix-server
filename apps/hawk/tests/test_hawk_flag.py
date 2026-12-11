from io import StringIO
from unittest import mock

import httpx
from django.core.management import CommandError, call_command
from django.test import override_settings

from apps.entry.models import FigureLocation
from apps.event.models import Event
from apps.hawk.client.client import HawkClient
from apps.hawk.tests.mock_hawk import BASE_URL, TOKEN, HawkEntitiesMixin
from utils.tests import HelixTestCase


class HawkFlagMixin(HawkEntitiesMixin):
    def setUp(self):
        super().setUp()
        # Processed rows at versions None, 1, 2, 3, plus a row without a valid input.
        self.locations = {}
        for version in [None, 1, 2, 3]:
            location = self.create_location()
            FigureLocation.objects.filter(pk=location.pk).update(hawk_processing_needed=False, hawk_version=version)
            self.locations[version] = location.pk
        self.invalid = self.create_location(lat=95).pk
        FigureLocation.objects.filter(pk=self.invalid).update(hawk_version=1)
        self.already_flagged = self.create_location().pk

    def flag(self, *args):
        out = StringIO()
        call_command("hawk_flag", *args, stdout=out)
        return out.getvalue()

    def flagged(self):
        return set(
            FigureLocation.objects.filter(hawk_processing_needed=True)
            .exclude(pk=self.already_flagged)
            .values_list("pk", flat=True)
        )

    def ids(self, *versions):
        return {self.locations[version] for version in versions}


class TestHawkFlag(HawkFlagMixin, HelixTestCase):
    def test_all_rows(self):
        output = self.flag("--job", "fill_pcode")
        self.assertEqual(self.flagged(), self.ids(None, 1, 2, 3))
        self.assertIn("Flagged 4 fill_pcode entities", output)

    def test_below_version(self):
        output = self.flag("--job", "fill_pcode", "--below-version", "3")
        self.assertEqual(self.flagged(), self.ids(None, 1, 2))
        self.assertIn("Flagged 3", output)

    def test_ids(self):
        selected = self.ids(None, 3) | {self.invalid}
        self.flag("--job", "fill_pcode", "--ids", ",".join(str(pk) for pk in selected))
        self.assertEqual(self.flagged(), self.ids(None, 3))

    def test_below_version_and_ids(self):
        self.flag("--job", "fill_pcode", "--below-version", "2", "--ids", f"{self.locations[1]},{self.locations[3]}")
        self.assertEqual(self.flagged(), self.ids(1))

    def test_dry_run(self):
        output = self.flag("--job", "fill_pcode", "--below-version", "2", "--dry-run")
        self.assertEqual(self.flagged(), set())
        self.assertIn("Would flag 2 fill_pcode entities", output)

    def test_invalid_input_rows_are_never_flagged(self):
        self.flag("--job", "fill_pcode")
        self.assertFalse(FigureLocation.objects.get(pk=self.invalid).hawk_processing_needed)

    def test_rerun_flags_nothing_new(self):
        self.flag("--job", "fill_pcode")
        self.assertIn("Flagged 0", self.flag("--job", "fill_pcode"))

    def test_keeps_modified_at(self):
        event = self.create_event()
        Event.objects.filter(pk=event.pk).update(hawk_processing_needed=False, modified_at="2020-01-01T00:00:00Z")

        output = self.flag("--job", "fill_event_narrative")

        event.refresh_from_db()
        self.assertTrue(event.hawk_processing_needed)
        self.assertEqual(event.modified_at.isoformat(), "2020-01-01T00:00:00+00:00")
        self.assertIn("Flagged 1 fill_event_narrative entities", output)

    def test_chunks(self):
        with mock.patch("apps.hawk.management.commands.hawk_flag.CHUNK_SIZE", 3):
            output = self.flag("--job", "fill_pcode")
        self.assertEqual(self.flagged(), self.ids(None, 1, 2, 3))
        self.assertIn("Flagged 4", output)

    def test_flag_restarts_the_push_count(self):
        FigureLocation.objects.filter(pk=self.locations[1]).update(
            hawk_last_sent="2020-01-01T00:00:00Z", hawk_request_count=5
        )
        self.flag("--job", "fill_pcode")
        row = FigureLocation.objects.values("hawk_processing_needed", "hawk_last_sent", "hawk_request_count").get(
            pk=self.locations[1]
        )
        self.assertEqual(row, {"hawk_processing_needed": True, "hawk_last_sent": None, "hawk_request_count": 0})

    def test_rows_with_a_missing_hash_are_hashed_and_flagged(self):
        FigureLocation.objects.filter(pk__in=self.ids(1, 3)).update(
            hawk_hash=None, hawk_last_sent="2020-01-01T00:00:00Z", hawk_request_count=5
        )
        expected_hash = FigureLocation.objects.get(pk=self.locations[2]).hawk_hash

        output = self.flag("--job", "fill_pcode", "--below-version", "3")

        self.assertEqual(self.flagged(), self.ids(None, 1, 2))
        self.assertIn("Flagged 3 fill_pcode entities", output)
        row = FigureLocation.objects.values("hawk_hash", "hawk_last_sent", "hawk_request_count").get(pk=self.locations[1])
        self.assertEqual(row, {"hawk_hash": expected_hash, "hawk_last_sent": None, "hawk_request_count": 0})
        # Outside the filter: left as it is.
        self.assertIsNone(FigureLocation.objects.get(pk=self.locations[3]).hawk_hash)
        # Invalid input: still no hash.
        self.assertIsNone(FigureLocation.objects.get(pk=self.invalid).hawk_hash)

    def test_dry_run_counts_rows_with_a_missing_hash(self):
        FigureLocation.objects.filter(pk__in=[self.locations[1], self.invalid]).update(hawk_hash=None)
        output = self.flag("--job", "fill_pcode", "--dry-run")
        self.assertIn("Would flag 4 fill_pcode entities", output)
        self.assertIsNone(FigureLocation.objects.get(pk=self.locations[1]).hawk_hash)
        self.assertEqual(self.flagged(), set())

    def test_version_options_are_exclusive(self):
        with self.assertRaises(CommandError):
            self.flag("--job", "fill_pcode", "--below-version", "2", "--below-current")

    def test_unknown_job(self):
        with self.assertRaises(CommandError):
            self.flag("--job", "fill_public_figure_analysis")

    def test_invalid_ids(self):
        with self.assertRaises(CommandError):
            self.flag("--job", "fill_pcode", "--ids", "1,x")


@override_settings(HAWK_INTEGRATION_ENABLED=True, HAWK_API_URL=BASE_URL, HAWK_API_TOKEN=TOKEN)
class TestHawkFlagBelowCurrent(HawkFlagMixin, HelixTestCase):
    def hawk(self, response):
        def handler(request):
            assert request.url.path == "/api/v1/jobs/"
            if isinstance(response, Exception):
                raise response
            return response

        client = HawkClient(BASE_URL, TOKEN, timeout=5, transport=httpx.MockTransport(handler))
        return mock.patch("apps.hawk.management.commands.hawk_flag.get_hawk_client", return_value=client)

    def test_below_current(self):
        jobs = {"fill_pcode": {"version": 3}, "fill_event_narrative": {"version": 1}}
        with self.hawk(httpx.Response(200, json=jobs)):
            output = self.flag("--job", "fill_pcode", "--below-current")
        self.assertEqual(self.flagged(), self.ids(None, 1, 2))
        self.assertIn("below version 3", output)

    def test_below_current_with_ids_and_dry_run(self):
        jobs = {"fill_pcode": {"version": 2}}
        with self.hawk(httpx.Response(200, json=jobs)):
            output = self.flag("--job", "fill_pcode", "--below-current", "--ids", str(self.locations[1]), "--dry-run")
        self.assertEqual(self.flagged(), set())
        self.assertIn("Would flag 1", output)

    def test_below_current_unreachable(self):
        with self.hawk(httpx.ConnectError("refused")):
            with self.assertRaises(CommandError):
                self.flag("--job", "fill_pcode", "--below-current")
        self.assertEqual(self.flagged(), set())

    def test_below_current_job_missing(self):
        with self.hawk(httpx.Response(200, json={"fill_event_narrative": {"version": 1}})):
            with self.assertRaises(CommandError):
                self.flag("--job", "fill_pcode", "--below-current")

    @override_settings(HAWK_INTEGRATION_ENABLED=False)
    def test_below_current_disabled(self):
        with self.assertRaisesMessage(CommandError, "Hawk integration is disabled (HAWK_INTEGRATION_ENABLED is false)"):
            self.flag("--job", "fill_pcode", "--below-current")
        self.assertEqual(self.flagged(), set())
