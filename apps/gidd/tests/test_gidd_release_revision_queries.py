"""The revisions on one release (A10.1.4): every row, no row limit, no pagination, no filters.

Read through giddRelease(id) { revisions }, so a list never mixes releases. Behind login like the
release queries; any role can read, so a reviewer can check a round before the release goes out.
"""

from apps.crisis.models import Crisis
from apps.entry.models import Figure
from apps.gidd.models import GiddReleaseRevision
from apps.gidd.tests.test_gidd_release_mutations import make_release
from apps.users.enums import USER_ROLE
from utils.factories import CountryFactory, MonitoringSubRegionFactory
from utils.tests import HelixGraphQLTestCase, create_user_with_role

REVISIONS_QUERY = """
    query Revisions($id: ID!) {
      giddRelease(id: $id) {
        revisions {
          id
          year
          cause
          causeDisplay
          category
          categoryDisplay
          country { id iso3 }
          release { id }
        }
      }
    }
"""

CONFLICT = Crisis.CRISIS_TYPE.CONFLICT
DISASTER = Crisis.CRISIS_TYPE.DISASTER
IDPS = Figure.FIGURE_CATEGORY_TYPES.IDPS
ND = Figure.FIGURE_CATEGORY_TYPES.NEW_DISPLACEMENT


class TestGiddReleaseRevisionQueries(HelixGraphQLTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.user = create_user_with_role(
            USER_ROLE.GUEST.name,
            monitoring_sub_region=MonitoringSubRegionFactory.create().id,
        )
        self.afg = CountryFactory.create(iso3="AFG", idmc_short_name="Afghanistan")
        self.npl = CountryFactory.create(iso3="NPL", idmc_short_name="Nepal")
        self.release = make_release()
        self.other_release = make_release(version="2")
        for country, year, cause, category in (
            (self.npl, 2010, DISASTER, ND),
            (self.afg, 2012, CONFLICT, IDPS),
            (self.afg, 2010, CONFLICT, ND),
            (self.npl, 2015, CONFLICT, ND),
        ):
            self._revision(self.release, country, year, cause, category)
        self._revision(self.other_release, self.afg, 2010, CONFLICT, ND)

    def _revision(self, release, country, year, cause, category):
        return GiddReleaseRevision.objects.create(
            release=release, country=country, year=year, cause=cause, category=category
        )

    def _query(self, release=None, **variables):
        response = self.query(REVISIONS_QUERY, variables={"id": (release or self.release).id, **variables})
        self.assertResponseNoErrors(response)
        return response.json()["data"]["giddRelease"]["revisions"]

    def _keys(self, revisions):
        return [(row["country"]["iso3"], row["year"]) for row in revisions]

    def test_requires_login(self):
        response = self.query(REVISIONS_QUERY, variables={"id": self.release.id})
        self.assertResponseErrors(response)

    def test_lists_only_this_releases_rows(self):
        self.force_login(self.user)
        revisions = self._query()
        self.assertEqual(len(revisions), 4)
        self.assertEqual({row["release"]["id"] for row in revisions}, {str(self.release.id)})
        self.assertEqual(len(self._query(release=self.other_release)), 1)

    def test_order_is_country_then_year(self):
        self.force_login(self.user)
        self.assertEqual(
            self._keys(self._query()),
            [("AFG", 2010), ("AFG", 2012), ("NPL", 2010), ("NPL", 2015)],
        )

    def test_returns_enums_and_their_labels(self):
        self.force_login(self.user)
        row = next(row for row in self._query() if row["year"] == 2012)
        self.assertEqual((row["cause"], row["category"]), ("CONFLICT", "IDPS"))
        self.assertEqual((row["causeDisplay"], row["categoryDisplay"]), ("Conflict", "IDPs"))

    def test_returns_every_row_with_no_limit(self):
        for year in range(1900, 2000):
            self._revision(self.release, self.afg, year, CONFLICT, ND)
        self.force_login(self.user)
        self.assertEqual(len(self._query()), 104)

    def test_a_release_without_revisions_returns_an_empty_list(self):
        self.force_login(self.user)
        self.assertEqual(self._query(release=make_release(version="3")), [])
