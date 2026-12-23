"""saveGiddReleaseRevisions (A10.1.3) and the revision note on updateGiddRelease.

One mutation takes a release's whole revision table. Every row is validated before anything is
written, then the release's rows are replaced (delete all, bulk create). The release permission and
the metadata edit rule apply: any draft and the LIVE release are open at any time, any other
published release is refused. An allowed save records who made it on the release.
"""

import uuid

from apps.country.models import Country
from apps.crisis.models import Crisis
from apps.entry.models import Figure
from apps.gidd.models import GiddRelease, GiddReleaseRevision, StatusLog
from apps.gidd.tests.test_gidd_release_mutations import make_release
from apps.gidd.tests.test_release_edit_window import make_live, make_log
from apps.users.enums import USER_ROLE
from utils.factories import CountryFactory, MonitoringSubRegionFactory
from utils.tests import HelixGraphQLTestCase, create_user_with_role

SAVE_MUTATION = """
    mutation SaveRevisions($releaseId: ID!, $items: [GiddReleaseRevisionInputType!]!) {
      saveGiddReleaseRevisions(releaseId: $releaseId, items: $items) {
        ok
        errors
        result { id year cause category country { id } release { id } }
        deletedResult { id }
      }
    }
"""

RELEASE_UPDATE_MUTATION = """
    mutation UpdateRelease($data: GiddReleaseUpdateInputType!) {
      updateGiddRelease(data: $data) {
        ok
        errors
        result { id revisionNote lastModifiedBy { id } }
      }
    }
"""


class TestSaveGiddReleaseRevisions(HelixGraphQLTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.admin = create_user_with_role(
            USER_ROLE.ADMIN.name,
            monitoring_sub_region=MonitoringSubRegionFactory.create().id,
        )
        self.afg = CountryFactory.create(iso3="AFG")
        self.npl = CountryFactory.create(iso3="NPL")
        self.release = make_release()  # A draft.

    def _row(self, iso3="AFG", year=2023, cause="CONFLICT", category="NEW_DISPLACEMENT", row_uuid=None):
        return {"uuid": row_uuid or str(uuid.uuid4()), "iso3": iso3, "year": year, "cause": cause, "category": category}

    def _revision(self, release=None, country=None, year=2023):
        return GiddReleaseRevision.objects.create(
            release=release or self.release,
            country=country or self.afg,
            year=year,
            cause=Crisis.CRISIS_TYPE.CONFLICT,
            category=Figure.FIGURE_CATEGORY_TYPES.NEW_DISPLACEMENT,
        )

    def _save(self, rows, release=None, release_id=None):
        release_id = release_id if release_id is not None else (release or self.release).id
        response = self.query(SAVE_MUTATION, variables={"releaseId": release_id, "items": rows})
        self.assertResponseNoErrors(response)
        return response.json()["data"]["saveGiddReleaseRevisions"]

    def _update_release(self, **data):
        response = self.query(RELEASE_UPDATE_MUTATION, variables={"data": {"id": self.release.id, **data}})
        self.assertResponseNoErrors(response)
        return response.json()["data"]["updateGiddRelease"]

    def _published_live(self, completed_days_ago):
        make_log(self.release, self.admin, StatusLog.Status.SUCCESS, completed_days_ago=completed_days_ago)
        return make_live(self.release)

    def _ids(self):
        return list(GiddReleaseRevision.objects.order_by("id").values_list("id", flat=True))

    @staticmethod
    def _row_errors(content):
        """{row uuid: errors} from the revisions field's array errors."""
        field = next(error for error in content["errors"] if error["field"] == "revisions")
        return {each["key"]: each for each in field["arrayErrors"]}

    # --- save -------------------------------------------------------------------------------

    def test_adds_rows_to_an_empty_release(self):
        self.force_login(self.admin)
        content = self._save([self._row(), self._row(iso3="NPL", cause="DISASTER", category="IDPS")])
        self.assertTrue(content["ok"], content)
        self.assertEqual(len(content["result"]), 2)
        self.assertEqual(content["deletedResult"], [])
        self.assertEqual(
            set(self.release.revisions.values_list("country_id", "year", "cause", "category")),
            {
                (self.afg.id, 2023, Crisis.CRISIS_TYPE.CONFLICT, Figure.FIGURE_CATEGORY_TYPES.NEW_DISPLACEMENT),
                (self.npl.id, 2023, Crisis.CRISIS_TYPE.DISASTER, Figure.FIGURE_CATEGORY_TYPES.IDPS),
            },
        )
        self.release.refresh_from_db()
        self.assertEqual(self.release.last_modified_by, self.admin)

    def test_replaces_every_row_of_the_release(self):
        old = [self._revision(), self._revision(year=2020)]
        self.force_login(self.admin)
        content = self._save([self._row(year=2020), self._row(iso3="NPL")])
        self.assertTrue(content["ok"], content)
        self.assertEqual({row["id"] for row in content["deletedResult"]}, {str(r.id) for r in old})
        self.assertFalse(GiddReleaseRevision.objects.filter(id__in=[r.id for r in old]).exists())
        self.assertEqual(self.release.revisions.count(), 2)

    def test_an_empty_list_deletes_every_row(self):
        self._revision()
        self.force_login(self.admin)
        content = self._save([])
        self.assertTrue(content["ok"], content)
        self.assertEqual(len(content["deletedResult"]), 1)
        self.assertFalse(self.release.revisions.exists())

    def test_other_releases_are_untouched(self):
        other = self._revision(release=make_release(version="2"))
        self.force_login(self.admin)
        self.assertTrue(self._save([self._row(iso3="NPL")])["ok"])
        self.assertTrue(GiddReleaseRevision.objects.filter(id=other.id).exists())

    def test_iso3_is_matched_case_insensitively(self):
        self.force_login(self.admin)
        content = self._save([self._row(iso3="afg")])
        self.assertTrue(content["ok"], content)
        self.assertEqual(content["result"][0]["country"]["id"], str(self.afg.id))

    # --- validation -------------------------------------------------------------------------

    def test_every_bad_row_is_reported_by_its_uuid_and_nothing_is_written(self):
        existing = self._revision()
        self.force_login(self.admin)
        good = self._row(year=2020)
        unknown_iso3 = self._row(iso3="XXX")
        bad_cause = self._row(cause="OTHER")
        bad_category = self._row(category="RETURNEES")
        content = self._save([good, unknown_iso3, bad_cause, bad_category])
        self.assertFalse(content["ok"])
        errors = self._row_errors(content)
        self.assertEqual(set(errors), {unknown_iso3["uuid"], bad_cause["uuid"], bad_category["uuid"]})
        self.assertIn("iso3", str(errors[unknown_iso3["uuid"]]))
        self.assertIn("cause", str(errors[bad_cause["uuid"]]))
        self.assertIn("category", str(errors[bad_category["uuid"]]))
        self.assertEqual(self._ids(), [existing.id])

    def test_repeated_rows_are_reported_on_each_repeat(self):
        existing = self._revision()
        self.force_login(self.admin)
        first, repeat, other = self._row(year=2020), self._row(year=2020), self._row(iso3="NPL")
        content = self._save([first, repeat, other])
        self.assertFalse(content["ok"])
        self.assertEqual(set(self._row_errors(content)), {first["uuid"], repeat["uuid"]})
        self.assertEqual(self._ids(), [existing.id])

    def test_list_longer_than_three_rows_per_country_is_refused(self):
        self.force_login(self.admin)
        limit = 3 * Country.objects.count()
        rows = [self._row(year=1900 + i) for i in range(limit + 1)]
        content = self._save(rows)
        self.assertFalse(content["ok"])
        self.assertIn(str(limit), str(content["errors"]))
        self.assertFalse(GiddReleaseRevision.objects.exists())
        self.assertTrue(self._save(rows[:limit])["ok"])

    def test_unknown_release(self):
        self.force_login(self.admin)
        self.assertFalse(self._save([self._row()], release_id=0)["ok"])
        self.assertFalse(GiddReleaseRevision.objects.exists())

    # --- edit rule (same as release metadata) -----------------------------------------------

    def test_live_release_is_open_with_no_time_limit(self):
        self._published_live(completed_days_ago=30)
        self.force_login(self.admin)
        self.assertTrue(self._save([self._row()])["ok"])
        self.assertEqual(self.release.revisions.count(), 1)

    def test_published_release_that_is_no_longer_live_is_refused(self):
        self._published_live(completed_days_ago=1)
        make_live(make_release(version="2"))  # Another release goes live.
        self.release.refresh_from_db()
        revision = self._revision()
        self.force_login(self.admin)
        content = self._save([self._row(iso3="NPL")])
        self.assertFalse(content["ok"])
        self.assertIn(str(GiddRelease.NOT_EDITABLE_MESSAGE), str(content["errors"]))
        self.assertEqual(self._ids(), [revision.id])
        self.release.refresh_from_db()
        self.assertIsNone(self.release.last_modified_by)

    # --- permission -------------------------------------------------------------------------

    def test_only_release_managers_can_save(self):
        revision = self._revision()
        for role in (
            USER_ROLE.REGIONAL_COORDINATOR,
            USER_ROLE.MONITORING_EXPERT,
            USER_ROLE.DIRECTORS_OFFICE,
            USER_ROLE.REPORTING_TEAM,
            USER_ROLE.GUEST,
        ):
            with self.subTest(role=role.name):
                user = create_user_with_role(role.name, monitoring_sub_region=MonitoringSubRegionFactory.create().id)
                self.force_login(user)
                self.assertResponseErrors(
                    self.query(SAVE_MUTATION, variables={"releaseId": self.release.id, "items": [self._row(iso3="NPL")]})
                )
        self.assertEqual(self._ids(), [revision.id])

    def test_anonymous_is_refused(self):
        self.assertResponseErrors(
            self.query(SAVE_MUTATION, variables={"releaseId": self.release.id, "items": [self._row()]})
        )
        self.assertFalse(GiddReleaseRevision.objects.exists())

    # --- revision note (through updateGiddRelease) ------------------------------------------

    def test_sets_and_clears_the_revision_note(self):
        self.force_login(self.admin)
        content = self._update_release(revisionNote="Every IDPs figure was updated.")
        self.assertTrue(content["ok"], content)
        self.assertEqual(content["result"]["revisionNote"], "Every IDPs figure was updated.")
        self.assertEqual(content["result"]["lastModifiedBy"]["id"], str(self.admin.id))
        self.assertTrue(self._update_release(revisionNote="")["ok"])
        self.release.refresh_from_db()
        self.assertIsNone(self.release.revision_note)

    def test_note_only_edit_on_the_live_release_starts_no_data_run(self):
        self._published_live(completed_days_ago=1)
        runs = StatusLog.objects.count()
        self.force_login(self.admin)
        self.assertTrue(self._update_release(revisionNote="Note.")["ok"])
        self.assertEqual(StatusLog.objects.count(), runs)

    def test_note_on_a_published_release_that_is_no_longer_live_is_refused(self):
        self._published_live(completed_days_ago=1)
        make_live(make_release(version="2"))
        self.force_login(self.admin)
        self.assertFalse(self._update_release(revisionNote="Note.")["ok"])
