"""Published release metadata changes without a new cache key, so the export cache is cleared and warmed (A10.2.4).

These run with caching on, over an in-memory storage: the next download has to show the change.
"""

import io
import json
from io import StringIO
from unittest import mock

import openpyxl
from django.core.management import call_command
from django.test import override_settings
from django.utils import timezone

from apps.crisis.models import Crisis
from apps.entry.models import Figure
from apps.gidd import tasks
from apps.gidd.cache import GiddExportCache
from apps.gidd.models import GiddRelease, GiddReleaseRevision, ReleaseMetadata, StatusLog
from apps.gidd.tests.test_generation_lock import run_generation
from apps.gidd.tests.test_gidd_release_mutations import make_release
from apps.gidd.tests.test_gidd_release_revision_mutations import (
    RELEASE_UPDATE_MUTATION,
    SAVE_MUTATION,
    make_sheet,
)
from apps.users.enums import USER_ROLE
from helix import redis
from helix.caches import external_api_cache
from utils.factories import ClientFactory, CountryFactory, MonitoringSubRegionFactory
from utils.tests import HelixGraphQLTestCase, create_user_with_role

DISPLACEMENT_EXPORT_URL = "/external-api/gidd/displacements/displacement-export/"


class MemoryStorage:
    """The part of the external storage the export cache uses."""

    def __init__(self):
        self.files = {}

    def exists(self, name):
        return name in self.files

    def save(self, name, content):
        self.files[name] = content.read()
        return name

    def delete(self, name):
        del self.files[name]

    def url(self, name, **_):
        return f"/{name}"

    def listdir(self, prefix):
        prefix = prefix.rstrip("/") + "/"
        dirs, files = set(), []
        for name in self.files:
            if name.startswith(prefix):
                head, _, tail = name[len(prefix) :].partition("/")
                dirs.add(head) if tail else files.append(head)
        return sorted(dirs), files


@override_settings(GIDD_EXPORT_CACHE_DISABLED=False)
class TestGiddCacheRefresh(HelixGraphQLTestCase):
    CLIENT_CODE = "refresh-client"

    def setUp(self) -> None:
        super().setUp()
        self.admin = create_user_with_role(
            USER_ROLE.ADMIN.name,
            monitoring_sub_region=MonitoringSubRegionFactory.create().id,
        )
        self.force_login(self.admin)
        self.country = CountryFactory.create(iso3="NPL", idmc_short_name="Nepal")
        ReleaseMetadata.objects.create(release_year=2024, pre_release_year=2025, modified_by=self.admin)
        self.release = make_release(
            is_live=True, is_visible_in_gidd=True, status=GiddRelease.Status.PUBLISHED, citation="Old citation"
        )
        StatusLog.objects.create(
            triggered_by=self.admin,
            release=self.release,
            completed_at=timezone.now(),
            status=StatusLog.Status.SUCCESS,
        )
        GiddReleaseRevision.objects.create(
            release=self.release,
            country=self.country,
            year=2023,
            cause=Crisis.CRISIS_TYPE.DISASTER,
            category=Figure.FIGURE_CATEGORY_TYPES.NEW_DISPLACEMENT,
        )
        ClientFactory.create(code=self.CLIENT_CODE, is_active=True)
        external_api_cache.set("client_ids", [self.CLIENT_CODE], None)
        self.addCleanup(external_api_cache.delete, "client_ids")

        self.storage = MemoryStorage()
        for target in ("apps.gidd.cache", "apps.gidd.management.commands.gidd_helper"):
            patcher = mock.patch(f"{target}.external_storage", self.storage)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _download(self):
        """The displacement README as a client gets it."""
        response = self._client.get(DISPLACEMENT_EXPORT_URL, {"client_id": self.CLIENT_CODE})
        self.assertEqual(response.status_code, 302, response.content)
        name = response.url[response.url.index(GiddExportCache.FILE_DESTINATION_PREFIX) :]
        sheet = openpyxl.load_workbook(io.BytesIO(self.storage.files[name]), read_only=True)["README"]
        return "\n".join("\t".join("" if cell is None else str(cell) for cell in row) for row in sheet.values)

    def _exports(self):
        return {name.split("/")[2] for name in self.storage.files}

    def _mutate(self, mutation, variables):
        with self.captureOnCommitCallbacks(execute=True):
            response = self.query(mutation, variables=variables)
        self.assertResponseNoErrors(response)
        (content,) = response.json()["data"].values()
        return content

    def _update_release(self, release=None, **data):
        return self._mutate(RELEASE_UPDATE_MUTATION, {"data": {"id": (release or self.release).id, **data}})

    def _save_revisions(self, release=None, iso3="NPL", **variables):
        file = io.BytesIO(make_sheet([{"iso3": iso3, "year": 2019, "cause": "CONFLICT", "category": "IDPS"}]))
        file.name = "revisions.xlsx"
        variables.update(releaseId=(release or self.release).id, file=None)
        with self.captureOnCommitCallbacks(execute=True):
            response = self._client.post(
                "/graphql",
                data={
                    "operations": json.dumps({"query": SAVE_MUTATION, "variables": variables}),
                    "map": json.dumps({"0": ["variables.file"]}),
                    "0": file,
                },
            )
        self.assertResponseNoErrors(response)
        return response.json()["data"]["saveGiddReleaseRevisions"]

    # --- the next download shows the change -------------------------------------------------

    def test_a_change_outside_the_triggers_stays_cached(self):
        # The premise of every test below: without a clear, the old file is served.
        self.assertIn("Old citation", self._download())
        GiddRelease.objects.update(citation="New citation")
        self.assertIn("Old citation", self._download())

    def test_live_release_edit(self):
        self._download()
        self.assertTrue(self._update_release(citation="New citation", revisionNote="New note")["ok"])
        self.assertEqual(self._exports(), {key.value for key in GiddExportCache.Key})
        readme = self._download()
        self.assertIn("New citation", readme)
        self.assertIn("New note", readme)
        self.assertNotIn("Old citation", readme)

    def test_live_release_revision_save(self):
        self.assertIn("\t2023\tDisaster\tInternal Displacements", self._download())
        self.assertTrue(self._save_revisions()["ok"])
        readme = self._download()
        self.assertIn("\t2019\tConflict\tIDPs", readme)
        self.assertNotIn("\t2023\tDisaster", readme)

    def test_live_release_revision_save_with_a_note(self):
        self.assertNotIn("Uploaded note", self._download())
        self.assertTrue(self._save_revisions(revisionNote="Uploaded note")["ok"])
        self.assertIn("Uploaded note", self._download())

    def test_visibility_change(self):
        make_release(
            version="old-release",
            release_date="2024-05-13",
            is_visible_in_gidd=True,
            status=GiddRelease.Status.PUBLISHED,
        )
        self.assertIn("old-release", self._download())
        old = GiddRelease.objects.get(version="old-release")
        args = ["--release-id", str(old.id), "--hidden", "--client-id", self.CLIENT_CODE]
        call_command("set_gidd_release_visibility", *args, stdout=StringIO())
        self.assertNotIn("old-release", self._download())

    def test_manual_clear_after_a_country_fix(self):
        self.assertIn("NPL\tNepal", self._download())
        self.country.idmc_short_name = "Nepal (corrected)"
        self.country.save()
        self.assertNotIn("Nepal (corrected)", self._download())
        call_command("gidd_helper", "clear", "--yes", stdout=StringIO())
        call_command("gidd_helper", "warmup", "--internal", stdout=StringIO())
        self.assertIn("NPL\tNepal (corrected)", self._download())

    # --- what refreshes, and how ------------------------------------------------------------

    def test_draft_edits_and_refused_saves_refresh_nothing(self):
        draft = make_release(version="draft")
        self.assertTrue(self._save_revisions(draft)["ok"])
        with mock.patch.object(tasks.refresh_gidd_export_cache, "delay") as delay:
            self.assertTrue(self._update_release(draft, citation="Draft citation")["ok"])
            self.assertTrue(self._save_revisions(draft)["ok"])
            self.assertFalse(self._update_release(citation="")["ok"])
            self.assertFalse(self._save_revisions(iso3="XXX")["ok"])
            delay.assert_not_called()
            self.assertTrue(self._update_release(citation="New citation")["ok"])
            delay.assert_called_once_with(clear=True)

    @override_settings(GIDD_EXPORT_CACHE_DISABLED=True)
    def test_nothing_is_refreshed_when_the_cache_is_disabled(self):
        with mock.patch.object(tasks.refresh_gidd_export_cache, "delay") as delay:
            self._update_release(citation="New citation")
        delay.assert_not_called()

    def _publish(self, insert_row=None):
        log = StatusLog.objects.create(triggered_by=self.admin, release=self.release)
        with self.captureOnCommitCallbacks(execute=True):
            run_generation(log.id, insert_row=insert_row)
        log.refresh_from_db()
        return log

    def test_a_successful_publish_warms_without_clearing(self):
        self.storage.files["gidd-cache-export/older-run/disaster-export/hash/a.xlsx"] = b""
        log = self._publish()
        self.assertEqual(log.status, StatusLog.Status.SUCCESS)
        runs = {name.split("/")[1] for name in self.storage.files}
        self.assertEqual(runs, {"older-run", GiddExportCache.last_release_date()})
        self.assertEqual(self._exports(), {key.value for key in GiddExportCache.Key})

    def test_a_failed_publish_warms_nothing(self):
        log = self._publish(insert_row=mock.Mock(side_effect=RuntimeError("boom")))
        self.assertEqual(log.status, StatusLog.Status.FAILED)
        self.assertEqual(self.storage.files, {})

    def test_the_internal_warmup_counts_no_client_usage(self):
        with mock.patch("utils.common.track_client") as track:
            call_command("gidd_helper", "warmup", "--internal", stdout=StringIO())
            track.assert_not_called()
            self._download()
            track.assert_called_once()

    def test_a_request_cannot_claim_to_be_internal(self):
        response = self._client.get(
            DISPLACEMENT_EXPORT_URL,
            {"is_gidd_internal_request": "True"},
            HTTP_IS_GIDD_INTERNAL_REQUEST="True",
        )
        self.assertEqual(response.status_code, 403)

    def test_a_refresh_waits_for_the_running_one_and_clears_at_once(self):
        self._download()
        lock = redis.get_lock(tasks.GIDD_CACHE_REFRESH_LOCK_KEY, 60)
        self.assertTrue(lock.acquire(blocking=False))
        try:
            with mock.patch.object(tasks.refresh_gidd_export_cache, "retry", side_effect=RuntimeError("retry")):
                with self.assertRaisesMessage(RuntimeError, "retry"):
                    tasks.refresh_gidd_export_cache(clear=True)
        finally:
            lock.release()
        self.assertEqual(self.storage.files, {})

    def test_a_failed_clear_is_retried_and_a_failed_warmup_is_not(self):
        self._download()
        with mock.patch.object(tasks.refresh_gidd_export_cache, "retry", side_effect=RuntimeError("retry")):
            with mock.patch.object(self.storage, "delete", side_effect=OSError), self.assertRaises(RuntimeError):
                tasks.refresh_gidd_export_cache(clear=True)
            with mock.patch.object(self.storage, "save", side_effect=OSError):
                tasks.refresh_gidd_export_cache(clear=True)
        self.assertEqual(self.storage.files, {})
