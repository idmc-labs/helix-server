"""
Contract tests for the public GIDD REST endpoints (`/external-api/gidd/...`).

These endpoints are consumed by external systems, so the serialized key set, the
key ORDER and the serialized values are a public contract. They are pinned here
so any change to `Meta.fields`, to a serializer field class, or to the way rows
are projected shows up as a test failure.
"""

import datetime
from unittest.mock import patch

from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext

from apps.contrib.redis_client_track import create_client_track_cache_key
from apps.crisis.models import Crisis
from apps.entry.models import ExternalApiDump, Figure
from apps.event.models import EventCode
from apps.gidd.models import (
    GiddDisplacement,
    GiddEvent,
    GiddEventDisplacement,
    GiddFigure,
    PublicFigureAnalysis,
    ReleaseMetadata,
    StatusLog,
)
from apps.gidd.rest_filters import DisaggregationFilterSet
from apps.gidd.views import (
    ConflictViewSet,
    CountryViewSet,
    DisasterViewSet,
    DisplacementDataViewSet,
    PublicFigureAnalysisViewSet,
)
from helix.caches import external_api_cache
from utils.common import round_and_remove_zero
from utils.factories import (
    ClientFactory,
    CountryFactory,
    DisasterCategoryFactory,
    DisasterSubCategoryFactory,
    DisasterSubTypeFactory,
    DisasterTypeFactory,
    EventCodeFactory,
    EventFactory,
    ViolenceFactory,
    ViolenceSubTypeFactory,
)
from utils.tests import HelixAPITestCase

COUNTRIES_URL = "/external-api/gidd/countries/"
CONFLICTS_URL = "/external-api/gidd/conflicts/"
DISASTERS_URL = "/external-api/gidd/disasters/"
DISPLACEMENTS_URL = "/external-api/gidd/displacements/"
PFA_URL = "/external-api/gidd/public-figure-analyses/"

# The paginated envelope produced by GiddLimitOffsetPagination. `last_updated`
# is appended LAST: the pagination class only calls `move_to_end` when the
# response data is an OrderedDict, and DRF 3.15 builds it as a plain dict, so
# the reordering never happens (the OpenAPI schema override, which advertises
# `last_updated` first, therefore disagrees with the wire format).
ENVELOPE_KEYS = ["count", "next", "previous", "results", "last_updated"]

COUNTRY_FIELDS = [
    "iso2",
    "iso3",
    "country_name",
]

CONFLICT_FIELDS = [
    "iso3",
    "country_name",
    "year",
    "new_displacement",
    "new_displacement_rounded",
    "total_displacement_rounded",
    "total_displacement",
]

DISASTER_FIELDS = [
    "iso3",
    "country_name",
    "year",
    "start_date",
    "start_date_accuracy",
    "end_date",
    "end_date_accuracy",
    "event_name",
    "new_displacement",
    "new_displacement_rounded",
    "total_displacement",
    "total_displacement_rounded",
    "hazard_category",
    "hazard_category_name",
    "hazard_sub_category",
    "hazard_sub_category_name",
    "hazard_type",
    "hazard_type_name",
    "hazard_sub_type",
    "hazard_sub_type_name",
    "event_codes",
    "event_codes_type",
]

DISPLACEMENT_FIELDS = [
    "iso3",
    "country_name",
    "year",
    "conflict_total_displacement_rounded",
    "conflict_total_displacement",
    "conflict_new_displacement_rounded",
    "conflict_new_displacement",
    "disaster_new_displacement_rounded",
    "disaster_new_displacement",
    "disaster_total_displacement_rounded",
    "disaster_total_displacement",
]

# NOTE: `figure_category` is listed twice in PublicFigureAnalysisSerializer.Meta.fields;
# DRF de-duplicates it, keeping the first position.
PFA_FIELDS = [
    "iso3",
    "year",
    "figure_cause",
    "figure_cause_name",
    "figure_category",
    "figure_category_name",
    "description",
    "figures",
    "figures_rounded",
]

RELEASE_YEAR = 2024
DATA_YEAR = 2020
LAST_RELEASE_DATE = datetime.datetime(2024, 5, 13, 12, 0, 0, tzinfo=datetime.timezone.utc)


class GiddRestApiMixin:
    """Fixtures shared by every endpoint test: a registered client, release
    metadata (the list filtersets refuse to run without it), a completed status
    log (drives `last_updated`) and two countries."""

    CLIENT_CODE = "gidd-rest-client"

    def setUp(self):
        super().setUp()
        self.gidd_client = ClientFactory.create(code=self.CLIENT_CODE, is_active=True)
        external_api_cache.set("client_ids", [self.CLIENT_CODE], None)

        ReleaseMetadata.objects.create(
            release_year=RELEASE_YEAR,
            pre_release_year=RELEASE_YEAR - 1,
            modified_by=self.user,
        )
        status_log = StatusLog.objects.create(
            triggered_by=self.user,
            status=StatusLog.Status.SUCCESS,
        )
        StatusLog.objects.filter(pk=status_log.pk).update(completed_at=LAST_RELEASE_DATE)

        self.country_afg = CountryFactory.create(iso3="AFG", iso2="AF", idmc_short_name="Afghanistan")
        # iso2 is nullable: pins how a NULL char field is serialized.
        self.country_npl = CountryFactory.create(iso3="NPL", iso2=None, idmc_short_name="Nepal")

    def tearDown(self):
        external_api_cache.delete("client_ids")
        super().tearDown()

    def get_list(self, url, **params):
        query = {"client_id": self.CLIENT_CODE, **params}
        response = self.client.get(url, query)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def by_iso3(self, payload):
        return {row["iso3"]: row for row in payload["results"]}

    def assert_envelope(self, payload, count):
        self.assertEqual(list(payload.keys()), ENVELOPE_KEYS)
        self.assertEqual(payload["last_updated"], "2024-05-13")
        self.assertEqual(payload["count"], count)
        self.assertIsNone(payload["next"])
        self.assertIsNone(payload["previous"])


class TestGiddCountryRestApi(GiddRestApiMixin, HelixAPITestCase):
    def test_contract_and_values(self):
        payload = self.get_list(COUNTRIES_URL)
        self.assert_envelope(payload, 2)
        self.assertEqual(list(payload["results"][0].keys()), COUNTRY_FIELDS)

        rows = self.by_iso3(payload)
        # `country_name` is `source="idmc_short_name"`.
        self.assertEqual(rows["AFG"], {"iso2": "AF", "iso3": "AFG", "country_name": "Afghanistan"})
        self.assertEqual(rows["NPL"], {"iso2": None, "iso3": "NPL", "country_name": "Nepal"})

    def test_list_query_count(self):
        # client lookup + COUNT + page + StatusLog.last_release_date
        with self.assertNumQueries(4):
            self.client.get(COUNTRIES_URL, {"client_id": self.CLIENT_CODE})


class TestGiddConflictRestApi(GiddRestApiMixin, HelixAPITestCase):
    def setUp(self):
        super().setUp()
        # The endpoint recomputes the rounded figures from the summed raw values, so the stored
        # `*_rounded` columns are never read: they are seeded wrong to prove it.
        GiddDisplacement.objects.create(
            country=self.country_afg,
            iso3="AFG",
            country_name="Afghanistan",
            year=DATA_YEAR,
            cause=Crisis.CRISIS_TYPE.CONFLICT,
            new_displacement=12345,
            new_displacement_rounded=999,
            total_displacement=54321,
            total_displacement_rounded=999,
        )
        # Every displacement figure NULL: rows are not filtered out by the
        # conflict filterset, so the NULLs must survive serialization.
        GiddDisplacement.objects.create(
            country=self.country_npl,
            iso3="NPL",
            country_name="Nepal",
            year=DATA_YEAR,
            cause=Crisis.CRISIS_TYPE.CONFLICT,
            new_displacement=None,
            new_displacement_rounded=None,
            total_displacement=None,
            total_displacement_rounded=None,
        )

    def test_contract_and_values(self):
        payload = self.get_list(CONFLICTS_URL)
        self.assert_envelope(payload, 2)
        self.assertEqual(list(payload["results"][0].keys()), CONFLICT_FIELDS)

        rows = self.by_iso3(payload)
        self.assertEqual(
            rows["AFG"],
            {
                "iso3": "AFG",
                "country_name": "Afghanistan",
                "year": DATA_YEAR,
                "new_displacement": 12345,
                "new_displacement_rounded": round_and_remove_zero(12345),
                "total_displacement_rounded": round_and_remove_zero(54321),
                "total_displacement": 54321,
            },
        )
        self.assertEqual(
            rows["NPL"],
            {
                "iso3": "NPL",
                "country_name": "Nepal",
                "year": DATA_YEAR,
                "new_displacement": None,
                "new_displacement_rounded": None,
                "total_displacement_rounded": None,
                "total_displacement": None,
            },
        )

    def test_violence_filter_scopes_the_conflict_sums(self):
        """This list aggregates before it serializes, so a typology filter has to reach the rows
        that feed the sums: a client that selects one violence type must not be handed the total
        every violence type produced."""
        iac = ViolenceFactory.create(name="International armed conflict")
        osv = ViolenceFactory.create(name="Other situations of violence")
        GiddDisplacement.objects.filter(iso3="AFG").update(violence=iac)
        GiddDisplacement.objects.create(
            country=self.country_afg,
            iso3="AFG",
            country_name="Afghanistan",
            year=DATA_YEAR,
            cause=Crisis.CRISIS_TYPE.CONFLICT,
            violence=osv,
            new_displacement=500,
            total_displacement=600,
        )
        self.assertEqual(self.by_iso3(self.get_list(CONFLICTS_URL))["AFG"]["new_displacement"], 12345 + 500)

        payload = self.get_list(CONFLICTS_URL, violence__in=iac.pk)
        self.assertEqual(self.by_iso3(payload)["AFG"]["new_displacement"], 12345)
        self.assertEqual(self.by_iso3(payload)["AFG"]["total_displacement"], 54321)
        # NPL carries no violence, so it leaves `results` and `count` rather than summing to NULL.
        self.assertEqual([row["iso3"] for row in payload["results"]], ["AFG"])
        self.assertEqual(payload["count"], 1)

    def test_release_environment_filter_drops_future_years(self):
        GiddDisplacement.objects.create(
            country=self.country_afg,
            iso3="AFG",
            country_name="Afghanistan",
            year=RELEASE_YEAR + 1,
            cause=Crisis.CRISIS_TYPE.CONFLICT,
            new_displacement=1,
        )
        self.assertEqual(self.get_list(CONFLICTS_URL)["count"], 2)

    def test_list_query_count(self):
        # client lookup + ReleaseMetadata + COUNT + page + StatusLog.last_release_date
        with self.assertNumQueries(5):
            self.client.get(CONFLICTS_URL, {"client_id": self.CLIENT_CODE})


class TestGiddDisasterRestApi(GiddRestApiMixin, HelixAPITestCase):
    def setUp(self):
        super().setUp()
        self.hazard_category = DisasterCategoryFactory.create(name="Natural")
        self.hazard_sub_category = DisasterSubCategoryFactory.create(name="Geophysical", category=self.hazard_category)
        self.hazard_type = DisasterTypeFactory.create(name="Earthquake", disaster_sub_category=self.hazard_sub_category)
        self.hazard_sub_type = DisasterSubTypeFactory.create(name="Ground shaking", type=self.hazard_type)

        # The event table holds both causes, so every disaster row must say so: the endpoint
        # filters on it, and the column is NOT NULL.
        self.hazard_kwargs = dict(
            cause=Crisis.CRISIS_TYPE.DISASTER,
            hazard_category=self.hazard_category,
            hazard_sub_category=self.hazard_sub_category,
            hazard_type=self.hazard_type,
            hazard_sub_type=self.hazard_sub_type,
        )

        # The dump publishes the stored `all_country_event_codes` columns, frozen at generation
        # time. The `EventCode` rows below carry DIFFERENT codes from those columns, so an endpoint
        # that derived them live would fail here -- that is the release-snapshot property.
        self.event = EventFactory.create(
            name="Afghanistan: Earthquake - Herat - June 2020",
            event_type=Crisis.CRISIS_TYPE.DISASTER,
        )
        for code, code_type in (
            ("LIVE-EDIT-1", EventCode.EVENT_CODE_TYPE.GLIDE_NUMBER),
            ("LIVE-EDIT-2", EventCode.EVENT_CODE_TYPE.GOV_ASSIGNED_IDENTIFIER),
        ):
            EventCodeFactory.create(event=self.event, country=self.country_afg, event_code=code, event_code_type=code_type)

        GiddEventDisplacement.objects.create(
            event=self.event,
            event_raw_id=self.event.id,
            country=self.country_afg,
            iso3="AFG",
            country_name="Afghanistan",
            year=DATA_YEAR,
            event_name="Afghanistan: Earthquake - Herat - June 2020",
            start_date=datetime.date(2020, 6, 1),
            start_date_accuracy="Day",
            end_date=datetime.date(2020, 6, 30),
            end_date_accuracy="Month",
            new_displacement=12345,
            new_displacement_rounded=12000,
            total_displacement=54321,
            total_displacement_rounded=54000,
            hazard_category_name="Natural",
            hazard_sub_category_name="Geophysical",
            hazard_type_name="Earthquake",
            hazard_sub_type_name="Ground shaking",
            # The per-country columns hold different values from the all-country ones, so the
            # assertion below can only pass if the serializer reads `all_country_event_codes*`.
            event_codes=["PER-COUNTRY-1"],
            event_codes_type=["Government Assigned Identifier"],
            all_country_event_codes=["GLIDE-1", "GLIDE-2"],
            all_country_event_codes_type=["Glide Number", "Government Assigned Identifier"],
            displacement_occurred=[Figure.DISPLACEMENT_OCCURRED.BEFORE.value],
            **self.hazard_kwargs,
        )
        # Awkward row: NULL dates, NULL accuracies, empty array fields, NULL
        # `new_displacement` (kept in the list only because total_displacement > 0),
        # blank cached hazard names.
        GiddEventDisplacement.objects.create(
            country=self.country_npl,
            iso3="NPL",
            country_name="Nepal",
            year=DATA_YEAR,
            event_name="Nepal: Flood",
            start_date=None,
            start_date_accuracy=None,
            end_date=None,
            end_date_accuracy=None,
            new_displacement=None,
            new_displacement_rounded=None,
            total_displacement=7,
            total_displacement_rounded=None,
            hazard_category_name="",
            hazard_sub_category_name="",
            hazard_type_name="",
            hazard_sub_type_name="",
            event_codes=[],
            event_codes_type=[],
            **self.hazard_kwargs,
        )

    def test_contract_and_values(self):
        payload = self.get_list(DISASTERS_URL)
        self.assert_envelope(payload, 2)
        self.assertEqual(list(payload["results"][0].keys()), DISASTER_FIELDS)

        rows = self.by_iso3(payload)
        self.assertEqual(
            rows["AFG"],
            {
                "iso3": "AFG",
                "country_name": "Afghanistan",
                "year": DATA_YEAR,
                "start_date": "2020-06-01",
                "start_date_accuracy": "Day",
                "end_date": "2020-06-30",
                "end_date_accuracy": "Month",
                "event_name": "Afghanistan: Earthquake - Herat - June 2020",
                "new_displacement": 12345,
                "new_displacement_rounded": 12000,
                "total_displacement": 54321,
                "total_displacement_rounded": 54000,
                # hazard_* are PrimaryKeyRelatedField: the raw pk, not the label.
                "hazard_category": self.hazard_category.pk,
                "hazard_category_name": "Natural",
                "hazard_sub_category": self.hazard_sub_category.pk,
                "hazard_sub_category_name": "Geophysical",
                "hazard_type": self.hazard_type.pk,
                "hazard_type_name": "Earthquake",
                "hazard_sub_type": self.hazard_sub_type.pk,
                "hazard_sub_type_name": "Ground shaking",
                "event_codes": ["GLIDE-1", "GLIDE-2"],
                "event_codes_type": ["Glide Number", "Government Assigned Identifier"],
            },
        )
        self.assertEqual(
            rows["NPL"],
            {
                "iso3": "NPL",
                "country_name": "Nepal",
                "year": DATA_YEAR,
                "start_date": None,
                "start_date_accuracy": None,
                "end_date": None,
                "end_date_accuracy": None,
                "event_name": "Nepal: Flood",
                "new_displacement": None,
                "new_displacement_rounded": None,
                "total_displacement": 7,
                "total_displacement_rounded": None,
                "hazard_category": self.hazard_category.pk,
                "hazard_category_name": "",
                "hazard_sub_category": self.hazard_sub_category.pk,
                "hazard_sub_category_name": "",
                "hazard_type": self.hazard_type.pk,
                "hazard_type_name": "",
                "hazard_sub_type": self.hazard_sub_type.pk,
                "hazard_sub_type_name": "",
                "event_codes": [],
                "event_codes_type": [],
            },
        )

    def test_rows_without_any_displacement_are_excluded(self):
        # RestDisasterFilterSet keeps only rows reporting new OR total displacement.
        GiddEventDisplacement.objects.create(
            country=self.country_afg,
            iso3="AFG",
            country_name="Afghanistan",
            year=DATA_YEAR,
            event_name="Afghanistan: no displacement",
            new_displacement=None,
            total_displacement=None,
            **self.hazard_kwargs,
        )
        payload = self.get_list(DISASTERS_URL)
        self.assertEqual(payload["count"], 2)
        self.assertNotIn("Afghanistan: no displacement", [row["event_name"] for row in payload["results"]])

    def test_list_query_count(self):
        # client lookup + ReleaseMetadata + COUNT + page + StatusLog.last_release_date
        with self.assertNumQueries(5):
            self.client.get(DISASTERS_URL, {"client_id": self.CLIENT_CODE})


class TestGiddDisplacementDataRestApi(GiddRestApiMixin, HelixAPITestCase):
    def setUp(self):
        super().setUp()

        # The endpoint conditional-sums the cause-tagged rollup, so the split it publishes needs
        # one row per cause. A cause with no row at all must still serialize as NULL, not 0.
        def seed(country, cause, nd, idps):
            GiddDisplacement.objects.create(
                country=country,
                iso3=country.iso3,
                country_name=country.idmc_short_name,
                year=DATA_YEAR,
                cause=cause,
                new_displacement=nd,
                total_displacement=idps,
            )

        seed(self.country_afg, Crisis.CRISIS_TYPE.CONFLICT, 11, 2222)
        seed(self.country_afg, Crisis.CRISIS_TYPE.DISASTER, 33333, 444444)
        # Only one non-NULL figure, so the row survives the filterset while every other field
        # exercises the NULL path -- and NPL has no disaster row at all.
        seed(self.country_npl, Crisis.CRISIS_TYPE.CONFLICT, None, 9)

    def test_contract_and_values(self):
        payload = self.get_list(DISPLACEMENTS_URL)
        self.assert_envelope(payload, 2)
        self.assertEqual(list(payload["results"][0].keys()), DISPLACEMENT_FIELDS)

        rows = self.by_iso3(payload)
        self.assertEqual(
            rows["AFG"],
            {
                "iso3": "AFG",
                "country_name": "Afghanistan",
                "year": DATA_YEAR,
                "conflict_new_displacement": 11,
                "conflict_new_displacement_rounded": round_and_remove_zero(11),
                "conflict_total_displacement": 2222,
                "conflict_total_displacement_rounded": round_and_remove_zero(2222),
                "disaster_new_displacement": 33333,
                "disaster_new_displacement_rounded": round_and_remove_zero(33333),
                "disaster_total_displacement": 444444,
                "disaster_total_displacement_rounded": round_and_remove_zero(444444),
            },
        )
        self.assertEqual(
            rows["NPL"],
            {
                "iso3": "NPL",
                "country_name": "Nepal",
                "year": DATA_YEAR,
                "conflict_new_displacement": None,
                "conflict_new_displacement_rounded": None,
                "conflict_total_displacement": 9,
                "conflict_total_displacement_rounded": round_and_remove_zero(9),
                "disaster_new_displacement": None,
                "disaster_new_displacement_rounded": None,
                "disaster_total_displacement": None,
                "disaster_total_displacement_rounded": None,
            },
        )

    def test_all_null_row_is_excluded(self):
        GiddDisplacement.objects.create(
            country=self.country_afg,
            iso3="AFG",
            country_name="Afghanistan",
            year=DATA_YEAR + 1,
            cause=Crisis.CRISIS_TYPE.CONFLICT,
        )
        self.assertEqual(self.get_list(DISPLACEMENTS_URL)["count"], 2)

    def test_violence_sub_type_filter_scopes_the_conflict_sums(self):
        """The conflict counterpart of `hazard_type__in`: it must scope the rows that feed the
        sums, not merely drop whole country-years, or the dashboard's download would publish
        totals the dashboard never showed."""
        iac = ViolenceSubTypeFactory.create(name="IAC")
        niac = ViolenceSubTypeFactory.create(name="NIAC")
        GiddDisplacement.objects.filter(iso3="AFG", cause=Crisis.CRISIS_TYPE.CONFLICT).update(violence_sub_type=iac)
        GiddDisplacement.objects.create(
            country=self.country_afg,
            iso3="AFG",
            country_name="Afghanistan",
            year=DATA_YEAR,
            cause=Crisis.CRISIS_TYPE.CONFLICT,
            violence_sub_type=niac,
            new_displacement=500,
            total_displacement=600,
        )

        unscoped = self.by_iso3(self.get_list(DISPLACEMENTS_URL))["AFG"]
        self.assertEqual(unscoped["conflict_new_displacement"], 11 + 500)

        scoped = self.by_iso3(self.get_list(DISPLACEMENTS_URL, violence_sub_type__in=iac.pk))["AFG"]
        self.assertEqual(scoped["conflict_new_displacement"], 11)
        self.assertEqual(scoped["conflict_total_displacement"], 2222)
        # The excluded sub type's row is gone from the aggregate, not just hidden.
        self.assertEqual(scoped["conflict_new_displacement_rounded"], round_and_remove_zero(11))

    def test_violence_sub_type_filter_drops_country_years_it_excludes(self):
        """NPL carries only the unselected sub type, so it must leave `results` and `count` --
        column hiding on the client cannot fix a pager that counted it."""
        iac = ViolenceSubTypeFactory.create(name="IAC")
        niac = ViolenceSubTypeFactory.create(name="NIAC")
        GiddDisplacement.objects.filter(iso3="AFG", cause=Crisis.CRISIS_TYPE.CONFLICT).update(violence_sub_type=iac)
        GiddDisplacement.objects.filter(iso3="NPL").update(violence_sub_type=niac)

        payload = self.get_list(DISPLACEMENTS_URL, cause="conflict", violence_sub_type__in=iac.pk)
        self.assertEqual([row["iso3"] for row in payload["results"]], ["AFG"])
        self.assertEqual(payload["count"], 1)

    def test_hazard_filter_scopes_the_disaster_sums(self):
        """The disaster mirror of the violence sub type test: the hazard levels apply to the same
        rollup, so they must scope the disaster sums the same way."""
        geophysical = DisasterSubCategoryFactory.create(name="Geophysical")
        climatological = DisasterSubCategoryFactory.create(name="Climatological")
        GiddDisplacement.objects.filter(iso3="AFG", cause=Crisis.CRISIS_TYPE.DISASTER).update(
            hazard_sub_category=geophysical
        )
        GiddDisplacement.objects.create(
            country=self.country_afg,
            iso3="AFG",
            country_name="Afghanistan",
            year=DATA_YEAR,
            cause=Crisis.CRISIS_TYPE.DISASTER,
            hazard_sub_category=climatological,
            new_displacement=700,
            total_displacement=800,
        )

        unscoped = self.by_iso3(self.get_list(DISPLACEMENTS_URL))["AFG"]
        self.assertEqual(unscoped["disaster_new_displacement"], 33333 + 700)

        scoped = self.by_iso3(self.get_list(DISPLACEMENTS_URL, hazard_sub_category__in=geophysical.pk))["AFG"]
        self.assertEqual(scoped["disaster_new_displacement"], 33333)
        self.assertEqual(scoped["disaster_total_displacement"], 444444)
        self.assertEqual(scoped["disaster_new_displacement_rounded"], round_and_remove_zero(33333))
        # Conflict rows carry no hazard, so they feed nothing: the pairing with `cause` is not a
        # convention, the other cause's split really is gone.
        self.assertIsNone(scoped["conflict_new_displacement"])

    def test_list_query_count(self):
        # client lookup + ReleaseMetadata + COUNT + page + StatusLog.last_release_date
        with self.assertNumQueries(5):
            self.client.get(DISPLACEMENTS_URL, {"client_id": self.CLIENT_CODE})


class TestGiddDisaggregationFilterSet(GiddRestApiMixin, HelixAPITestCase):
    """The two disaggregation actions hand their queryset to an S3-backed export cache, so the
    filterset is driven directly here."""

    def setUp(self):
        super().setUp()
        self.gidd_event = GiddEvent.objects.create(
            name="Afghanistan: Earthquake",
            cause=Crisis.CRISIS_TYPE.DISASTER,
            event_codes=[],
            event_codes_type=[],
            event_codes_iso3=[],
        )

    def make_figure(self, figure_raw_id, cause=Crisis.CRISIS_TYPE.DISASTER, **kwargs):
        return GiddFigure.objects.create(
            country=self.country_afg,
            iso3="AFG",
            country_name="Afghanistan",
            year=DATA_YEAR,
            cause=cause,
            figure_raw_id=figure_raw_id,
            gidd_event=self.gidd_event,
            unit=Figure.UNIT.PERSON,
            reported=100,
            total_figures=100,
            **kwargs,
        )

    def filtered_ids(self, **params):
        filterset = DisaggregationFilterSet(data=params, queryset=GiddFigure.objects.all())
        return sorted(filterset.qs.values_list("figure_raw_id", flat=True))

    def test_disaster_category_filter_selects_only_its_own_figures(self):
        natural = DisasterCategoryFactory.create(name="Natural")
        technological = DisasterCategoryFactory.create(name="Technological")
        self.make_figure(1, disaster_category=natural)
        self.make_figure(2, disaster_category=technological)

        self.assertEqual(self.filtered_ids(), [1, 2])
        self.assertEqual(self.filtered_ids(disaster_category__in=str(natural.pk)), [1])

    def test_violence_filter_selects_only_its_own_figures(self):
        iac = ViolenceFactory.create(name="International armed conflict")
        osv = ViolenceFactory.create(name="Other situations of violence")
        self.make_figure(1, cause=Crisis.CRISIS_TYPE.CONFLICT, violence=iac)
        self.make_figure(2, cause=Crisis.CRISIS_TYPE.CONFLICT, violence=osv)

        self.assertEqual(self.filtered_ids(violence__in=str(osv.pk)), [2])


DISAGGREGATION_URL = "/external-api/gidd/disaggregations/"

DISAGGREGATION_FIELDS = [
    "id",
    "iso3",
    "country_name",
    "geographical_region_name",
    "cause",
    "cause_name",
    "year",
    "category",
    "category_name",
    "unit",
    "unit_name",
    "reported",
    "household_size",
    "total_figures",
    "hazard_category",
    "hazard_sub_category",
    "hazard_type",
    "hazard_sub_type",
    "violence_type",
    "other_event_sub_type",
    "start_date",
    "start_date_accuracy",
    "start_date_accuracy_name",
    "end_date",
    "end_date_accuracy",
    "end_date_accuracy_name",
    "stock_date",
    "stock_date_accuracy",
    "stock_date_accuracy_name",
    "stock_reporting_date",
    "publishers",
    "sources",
    "sources_type",
    "sources_sub_type",
    "is_housing_destruction",
    "displacement_occurred",
    "displacement_occurred_name",
    "locations_coordinates",
    "locations_names",
    "locations_accuracy",
    "locations_accuracy_name",
    "locations_type",
    "locations_type_name",
    "locations_pcode",
    "locations_pcode_accuracy",
    "locations_pcode_accuracy_name",
    "locations_pcode_source",
    "event_id",
    "event_name",
    "event_cause",
    "event_cause_name",
    "event_main_trigger",
    "event_start_date",
    "event_end_date",
    "event_start_date_accuracy_name",
    "event_end_date_accuracy_name",
    "event_codes",
]


class TestGiddDisaggregationListRestApi(GiddRestApiMixin, HelixAPITestCase):
    def setUp(self):
        super().setUp()
        self.disaster_event = GiddEvent.objects.create(
            name="Afghanistan: Earthquake",
            cause=Crisis.CRISIS_TYPE.DISASTER,
            event_codes=[],
            event_codes_type=[],
            event_codes_iso3=[],
        )
        self.conflict_event = GiddEvent.objects.create(
            name="Afghanistan: Conflict",
            cause=Crisis.CRISIS_TYPE.CONFLICT,
            event_codes=[],
            event_codes_type=[],
            event_codes_iso3=[],
        )

    def make_figure(
        self,
        figure_raw_id,
        cause=Crisis.CRISIS_TYPE.DISASTER,
        category=Figure.FIGURE_CATEGORY_TYPES.NEW_DISPLACEMENT,
        country=None,
        event=None,
        **kwargs,
    ):
        country = country or self.country_afg
        return GiddFigure.objects.create(
            country=country,
            iso3=country.iso3,
            country_name=country.idmc_short_name,
            year=DATA_YEAR,
            cause=cause,
            figure_raw_id=figure_raw_id,
            gidd_event=event or (self.conflict_event if cause == Crisis.CRISIS_TYPE.CONFLICT else self.disaster_event),
            unit=Figure.UNIT.PERSON,
            category=category,
            reported=100,
            total_figures=100,
            **kwargs,
        )

    def ids(self, payload):
        return sorted(row["id"] for row in payload["results"])

    def test_contract_and_values(self):
        self.make_figure(
            1,
            cause=Crisis.CRISIS_TYPE.DISASTER,
            disaster_type_name="Flood",
            disaster_category_name="Natural",
            sources_type=["Government"],
            sources_sub_type=["Local Authorities"],
        )
        payload = self.get_list(DISAGGREGATION_URL)
        self.assert_envelope(payload, 1)
        row = payload["results"][0]
        self.assertEqual(list(row.keys()), DISAGGREGATION_FIELDS)

        self.assertEqual(row["id"], 1)
        self.assertEqual(row["iso3"], "AFG")
        self.assertEqual(row["cause"], Crisis.CRISIS_TYPE.DISASTER.value)
        self.assertEqual(row["cause_name"], "Disaster")
        self.assertEqual(row["category"], Figure.FIGURE_CATEGORY_TYPES.NEW_DISPLACEMENT.value)
        self.assertEqual(row["category_name"], "Internal Displacements")
        self.assertEqual(row["hazard_type"], "Flood")
        self.assertEqual(row["hazard_category"], "Natural")
        self.assertEqual(row["sources_type"], ["Government"])
        self.assertEqual(row["sources_sub_type"], ["Local Authorities"])
        self.assertEqual(row["event_name"], "Afghanistan: Earthquake")
        self.assertEqual(row["event_cause"], Crisis.CRISIS_TYPE.DISASTER.value)
        self.assertEqual(row["event_cause_name"], "Disaster")
        self.assertEqual(row["event_codes"], [])

    def test_a_registered_client_is_required(self):
        self.make_figure(1)
        response = self.client.get(DISAGGREGATION_URL)  # no client_id
        self.assertEqual(response.status_code, 403, response.content)

    def test_cause_filter_selects_only_its_cause(self):
        self.make_figure(1, cause=Crisis.CRISIS_TYPE.DISASTER)
        self.make_figure(2, cause=Crisis.CRISIS_TYPE.CONFLICT)
        self.assertEqual(self.ids(self.get_list(DISAGGREGATION_URL, cause="conflict")), [2])
        self.assertEqual(self.ids(self.get_list(DISAGGREGATION_URL, cause="disaster")), [1])

    def test_category_filter_selects_only_its_category(self):
        self.make_figure(1, category=Figure.FIGURE_CATEGORY_TYPES.NEW_DISPLACEMENT)
        self.make_figure(2, category=Figure.FIGURE_CATEGORY_TYPES.IDPS)
        # By name (case-insensitive) and by value, single and comma-separated.
        self.assertEqual(self.ids(self.get_list(DISAGGREGATION_URL, category="new_displacement")), [1])
        self.assertEqual(self.ids(self.get_list(DISAGGREGATION_URL, category="IDPS")), [2])
        self.assertEqual(
            self.ids(self.get_list(DISAGGREGATION_URL, category="NEW_DISPLACEMENT,IDPS")),
            [1, 2],
        )

    def test_an_unknown_category_is_refused(self):
        self.make_figure(1)
        response = self.client.get(DISAGGREGATION_URL, {"client_id": self.CLIENT_CODE, "category": "NOT_A_CATEGORY"})
        self.assertEqual(response.status_code, 400, response.content)

    def test_disaster_type_filter_scopes_rows(self):
        flood = DisasterTypeFactory.create(name="Flood")
        storm = DisasterTypeFactory.create(name="Storm")
        self.make_figure(1, disaster_type=flood)
        self.make_figure(2, disaster_type=storm)
        self.assertEqual(self.ids(self.get_list(DISAGGREGATION_URL, disaster_type__in=str(flood.pk))), [1])

    def test_violence_filter_scopes_rows(self):
        iac = ViolenceFactory.create(name="IAC")
        osv = ViolenceFactory.create(name="OSV")
        self.make_figure(1, cause=Crisis.CRISIS_TYPE.CONFLICT, violence=iac)
        self.make_figure(2, cause=Crisis.CRISIS_TYPE.CONFLICT, violence=osv)
        self.assertEqual(self.ids(self.get_list(DISAGGREGATION_URL, violence__in=str(osv.pk))), [2])

    def test_iso3_filter_scopes_rows(self):
        self.make_figure(1, country=self.country_afg)
        self.make_figure(2, country=self.country_npl)
        self.assertEqual(self.ids(self.get_list(DISAGGREGATION_URL, iso3__in="NPL")), [2])

    def test_sorting_is_limited_to_the_indexed_columns(self):
        self.make_figure(1)
        for key in ("id", "iso3", "year", "-iso3", "iso3,-year"):
            with self.subTest(ordering=key):
                response = self.client.get(DISAGGREGATION_URL, {"client_id": self.CLIENT_CODE, "ordering": key})
                self.assertEqual(response.status_code, 200, response.content)
        for key in ("country_name", "total_figures", "not_a_column"):
            with self.subTest(ordering=key):
                response = self.client.get(DISAGGREGATION_URL, {"client_id": self.CLIENT_CODE, "ordering": key})
                self.assertEqual(response.status_code, 400, response.content)

    def test_the_id_is_the_figure_id_and_not_the_primary_key(self):
        figure = self.make_figure(81377)
        self.assertNotEqual(figure.pk, 81377)
        self.assertEqual(self.ids(self.get_list(DISAGGREGATION_URL)), [81377])

    def test_event_codes_are_those_of_the_figure_country(self):
        event = GiddEvent.objects.create(
            name="Two countries",
            cause=Crisis.CRISIS_TYPE.DISASTER,
            event_codes=["AFG-1", "NPL-1"],
            event_codes_type=[EventCode.EVENT_CODE_TYPE.GLIDE_NUMBER.value] * 2,
            event_codes_iso3=["AFG", "NPL"],
        )
        self.make_figure(1, event=event)
        (row,) = self.get_list(DISAGGREGATION_URL)["results"]
        self.assertEqual(row["event_codes"], [["AFG-1", "Glide Number"]])

    def test_the_page_size_is_capped(self):
        self.make_figure(1)
        self.make_figure(2)
        with override_settings(GIDD_REST_MAX_PAGE_SIZE=1):
            payload = self.get_list(DISAGGREGATION_URL, limit=100000)
        self.assertEqual((payload["count"], len(payload["results"])), (2, 1))

    def test_only_json_is_returned(self):
        self.make_figure(1)
        response = self.client.get(DISAGGREGATION_URL, {"client_id": self.CLIENT_CODE}, HTTP_ACCEPT="text/html")
        self.assertEqual(response["Content-Type"], "application/json")
        response = self.client.get(DISAGGREGATION_URL, {"client_id": self.CLIENT_CODE, "format": "api"})
        self.assertEqual(response.status_code, 404)

    def test_every_order_ends_in_the_primary_key(self):
        self.make_figure(1)
        for params in ({}, {"ordering": "iso3"}, {"ordering": "-year"}, {"ordering": "id"}):
            with self.subTest(params), CaptureQueriesContext(connection) as queries:
                self.get_list(DISAGGREGATION_URL, **params)
            (page,) = [q["sql"] for q in queries if "gidd_giddfigure" in q["sql"] and "ORDER BY" in q["sql"]]
            order = page.split("ORDER BY")[1].split("LIMIT")[0]
            self.assertIn('"gidd_giddfigure"."id"', order.split(",")[-1])

    def test_the_same_request_pages_the_same_rows_in_the_same_order(self):
        for raw_id in range(6):
            self.make_figure(raw_id)
        first = self.client.get(
            DISAGGREGATION_URL, {"client_id": self.CLIENT_CODE, "ordering": "iso3", "limit": 3, "offset": 0}
        ).json()
        second = self.client.get(
            DISAGGREGATION_URL, {"client_id": self.CLIENT_CODE, "ordering": "iso3", "limit": 3, "offset": 3}
        ).json()
        seen = [row["id"] for row in first["results"]] + [row["id"] for row in second["results"]]
        self.assertEqual(len(seen), len(set(seen)), "a row came back on more than one page")
        self.assertEqual(first["count"], 6)


class TestGiddPublicFigureAnalysisRestApi(GiddRestApiMixin, HelixAPITestCase):
    def setUp(self):
        super().setUp()
        PublicFigureAnalysis.objects.create(
            iso3="AFG",
            year=DATA_YEAR,
            figure_cause=Crisis.CRISIS_TYPE.CONFLICT,
            figure_category=Figure.FIGURE_CATEGORY_TYPES.IDPS,
            figures=54321,
            figures_rounded=54000,
            description="Conflict IDPs analysis.",
            report_raw_id=1,
        )
        # Second enum member for both enum fields + NULL figures/description.
        PublicFigureAnalysis.objects.create(
            iso3="NPL",
            year=DATA_YEAR,
            figure_cause=Crisis.CRISIS_TYPE.DISASTER,
            figure_category=Figure.FIGURE_CATEGORY_TYPES.NEW_DISPLACEMENT,
            figures=None,
            figures_rounded=None,
            description=None,
            report_raw_id=2,
        )

    def test_contract_and_values(self):
        payload = self.get_list(PFA_URL)
        self.assert_envelope(payload, 2)
        self.assertEqual(list(payload["results"][0].keys()), PFA_FIELDS)

        rows = self.by_iso3(payload)
        # Enum fields serialize to the integer value; the *_name
        # SerializerMethodFields serialize to the human label.
        self.assertEqual(
            rows["AFG"],
            {
                "iso3": "AFG",
                "year": DATA_YEAR,
                "figure_cause": Crisis.CRISIS_TYPE.CONFLICT.value,
                "figure_cause_name": "Conflict",
                "figure_category": Figure.FIGURE_CATEGORY_TYPES.IDPS.value,
                "figure_category_name": "IDPs",
                "description": "Conflict IDPs analysis.",
                "figures": 54321,
                "figures_rounded": 54000,
            },
        )
        self.assertEqual(
            rows["NPL"],
            {
                "iso3": "NPL",
                "year": DATA_YEAR,
                "figure_cause": Crisis.CRISIS_TYPE.DISASTER.value,
                "figure_cause_name": "Disaster",
                "figure_category": Figure.FIGURE_CATEGORY_TYPES.NEW_DISPLACEMENT.value,
                "figure_category_name": "Internal Displacements",
                "description": None,
                "figures": None,
                "figures_rounded": None,
            },
        )

    def test_cause_filter_selects_enum_member(self):
        payload = self.get_list(PFA_URL, cause="disaster")
        self.assertEqual([row["iso3"] for row in payload["results"]], ["NPL"])

    def test_list_query_count(self):
        # client lookup + ReleaseMetadata + COUNT + page + StatusLog.last_release_date
        with self.assertNumQueries(5):
            self.client.get(PFA_URL, {"client_id": self.CLIENT_CODE})


class TestGiddRestApiClientTracking(GiddRestApiMixin, HelixAPITestCase):
    """The client-id tracking hook lives in `get_queryset()` (it calls
    `track_gidd`, which increments a per-day redis counter). A list request must
    therefore evaluate `get_queryset()` exactly once, or every request is counted
    twice against the client's quota."""

    ENDPOINTS = (
        (COUNTRIES_URL, CountryViewSet, ExternalApiDump.ExternalApiType.GIDD_COUNTRY_REST),
        (CONFLICTS_URL, ConflictViewSet, ExternalApiDump.ExternalApiType.GIDD_CONFLICT_REST),
        (DISASTERS_URL, DisasterViewSet, ExternalApiDump.ExternalApiType.GIDD_DISASTER_REST),
        (DISPLACEMENTS_URL, DisplacementDataViewSet, ExternalApiDump.ExternalApiType.GIDD_DISPLACEMENT_REST),
        (PFA_URL, PublicFigureAnalysisViewSet, ExternalApiDump.ExternalApiType.GIDD_PUBLIC_FIGURE_ANALYSIS_REST),
    )

    def test_get_queryset_is_called_once_per_list_request(self):
        for url, viewset, _api_type in self.ENDPOINTS:
            with self.subTest(url=url):
                calls = []
                original = viewset.get_queryset

                def counting_get_queryset(view_self, _original=original, _calls=calls):
                    _calls.append(view_self.request.path)
                    return _original(view_self)

                with patch.object(viewset, "get_queryset", counting_get_queryset):
                    response = self.client.get(url, {"client_id": self.CLIENT_CODE})
                self.assertEqual(response.status_code, 200, response.content)
                self.assertEqual(len(calls), 1, f"{url} evaluated get_queryset {len(calls)} times")

    def test_one_request_increments_the_tracking_counter_once(self):
        for url, _viewset, api_type in self.ENDPOINTS:
            with self.subTest(url=url):
                cache_key = create_client_track_cache_key(api_type, self.CLIENT_CODE)
                external_api_cache.delete(cache_key)
                self.client.get(url, {"client_id": self.CLIENT_CODE})
                self.assertEqual(external_api_cache.get(cache_key), 1)

    def test_unregistered_client_is_rejected(self):
        for url, _viewset, _api_type in self.ENDPOINTS:
            with self.subTest(url=url):
                response = self.client.get(url, {"client_id": "not-a-registered-client"})
                self.assertEqual(response.status_code, 403)
