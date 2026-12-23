from io import StringIO
from unittest import mock

from django.core.management import CommandError, call_command

from apps.gidd.cache import GiddExportCache
from apps.gidd.models import GiddRelease
from apps.gidd.tests.test_gidd_release_mutations import make_release
from helix.caches import external_api_cache
from utils.tests import HelixTestCase

COMMAND = "apps.gidd.management.commands.set_gidd_release_visibility.call_command"
HELPER = "apps.gidd.management.commands.gidd_helper"


class TestSetGiddReleaseVisibility(HelixTestCase):
    CLIENT_CODE = "visibility-client"

    def setUp(self) -> None:
        super().setUp()
        external_api_cache.set("client_ids", [self.CLIENT_CODE], None)
        self.addCleanup(external_api_cache.delete, "client_ids")
        self.release = make_release()

    def _call(self, *flags, release_id=None, client_id=CLIENT_CODE):
        call_command(
            "set_gidd_release_visibility",
            "--release-id",
            str(release_id or self.release.id),
            "--client-id",
            client_id,
            *flags,
            stdout=StringIO(),
            stderr=StringIO(),
        )
        self.release.refresh_from_db()

    def test_sets_the_flag_on_any_release_then_clears_and_warms(self):
        for status, is_live in [
            (GiddRelease.Status.DRAFT, False),
            (GiddRelease.Status.PUBLISHED, True),
            (GiddRelease.Status.PUBLISHED, False),
        ]:
            GiddRelease.objects.filter(id=self.release.id).update(status=status, is_live=is_live)
            for flag, expected in [("--visible", True), ("--hidden", False)]:
                with self.subTest(status=status, is_live=is_live, flag=flag), mock.patch(COMMAND) as helper:
                    self._call(flag)
                    self.assertEqual(self.release.is_visible_in_gidd, expected)
                    self.assertEqual(
                        [call.args[:2] for call in helper.call_args_list],
                        [
                            ("gidd_helper", "clear"),
                            ("gidd_helper", "warmup"),
                        ],
                    )

    def test_refusals_change_nothing(self):
        for kwargs, flags in [
            ({"release_id": self.release.id + 1000}, ["--visible"]),
            ({"client_id": "unknown"}, ["--visible"]),
            ({}, []),
            ({}, ["--visible", "--hidden"]),
        ]:
            with self.subTest(kwargs=kwargs, flags=flags), mock.patch(COMMAND) as helper:
                with self.assertRaises(CommandError):
                    self._call(*flags, **kwargs)
                helper.assert_not_called()
                self.release.refresh_from_db()
                self.assertFalse(self.release.is_visible_in_gidd)

    def _call_with_view(self, view):
        """Runs the real gidd_helper over a fake storage holding one cached file."""
        base = GiddExportCache.FILE_DESTINATION_PREFIX
        with mock.patch(f"{HELPER}.external_storage") as storage, mock.patch(f"{HELPER}.VIEW_MAP") as view_map:
            storage.listdir.side_effect = lambda path: ([], ["old.xlsx"]) if path == base else ([], [])
            view_map.__getitem__.return_value = (view, "/api/fake/")
            try:
                self._call("--visible")
            finally:
                storage.delete.assert_called_once_with(f"{base}/old.xlsx")

    def test_cache_is_cleared_and_every_export_warmed(self):
        view = mock.Mock(return_value=mock.Mock(status_code=302))
        self._call_with_view(view)
        self.assertEqual(view.call_count, 4)

    def test_failed_warmup_is_reported(self):
        for view in [mock.Mock(return_value=mock.Mock(status_code=403)), mock.Mock(side_effect=RuntimeError("boom"))]:
            with self.subTest(view=view), self.assertRaisesMessage(CommandError, "Failed to warm"):
                self._call_with_view(view)
