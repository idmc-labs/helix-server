"""The v2 base viewset applies every shared convention, and an unmatched v2 path is a 404 in the error shape."""

import gzip
import json

from django.test import SimpleTestCase, TestCase
from django.urls import path
from drf_spectacular.generators import SchemaGenerator
from rest_framework import serializers
from rest_framework.test import APIRequestFactory

from apps.crisis.models import Crisis
from apps.entry.models import ExternalApiDump
from apps.external.fields import KeyField
from apps.external.filters import Iso3Filter, StrictFilterSet
from apps.external.views import ExternalListViewSet
from apps.gidd.enums import CRISIS_TYPE_PUBLIC
from apps.gidd.models import GiddDisplacement
from helix.caches import external_api_cache
from utils.factories import ClientFactory, CountryFactory

CLIENT = "v2-base-viewset-client"


class DisplacementFilterSet(StrictFilterSet):
    iso3 = Iso3Filter()

    class Meta:
        model = GiddDisplacement
        fields = ()


class DisplacementSerializer(serializers.ModelSerializer):
    cause = KeyField(keys=CRISIS_TYPE_PUBLIC)

    class Meta:
        model = GiddDisplacement
        fields = ("iso3", "year", "cause", "total_displacement")


class DisplacementViewSet(ExternalListViewSet):
    queryset = GiddDisplacement.objects.all()
    serializer_class = DisplacementSerializer
    filterset_class = DisplacementFilterSet
    sort_fields = ["year", "iso3"]
    client_api_type = ExternalApiDump.ExternalApiType.GIDD_DISPLACEMENT_REST
    page_metadata_schema = {"generated_at": {"type": "string", "format": "date-time"}}

    def get_page_metadata(self):
        return {"generated_at": "2026-12-01T00:00:00Z"}


list_view = DisplacementViewSet.as_view({"get": "list"})


def get(gzip_accepted=False, **params):
    headers = {"HTTP_ACCEPT_ENCODING": "gzip"} if gzip_accepted else {}
    response = list_view(APIRequestFactory().get("/", params, **headers))
    response.render()
    return response


class TestExternalListViewSet(TestCase):
    def setUp(self):
        ClientFactory.create(code=CLIENT, is_active=True)
        external_api_cache.set("client_ids", [CLIENT], None)
        country = CountryFactory.create(iso3="NPL", iso2="NP", idmc_short_name="Nepal")
        for year in range(2000, 2030):
            GiddDisplacement.objects.create(
                country=country,
                iso3="NPL",
                country_name="Nepal",
                year=year,
                cause=Crisis.CRISIS_TYPE.DISASTER,
                total_displacement=0 if year == 2000 else None,
            )

    def tearDown(self):
        external_api_cache.delete("client_ids")

    def test_page(self):
        response = get(client_id=CLIENT, iso3="npl", sort="-year", limit=2)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(list(response.data), ["generated_at", "count", "next", "previous", "results"])
        self.assertEqual(response.data["count"], 30)
        self.assertEqual(
            [dict(row) for row in response.data["results"]],
            [
                {"iso3": "NPL", "year": 2029, "cause": "DISASTER", "total_displacement": None},
                {"iso3": "NPL", "year": 2028, "cause": "DISASTER", "total_displacement": None},
            ],
        )

    def test_reported_zero_stays_zero(self):
        response = get(client_id=CLIENT, sort="year", limit=1)
        self.assertEqual(response.data["results"][0]["total_displacement"], 0)

    def test_client_is_required(self):
        response = get(iso3="NPL")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.data["errors"][0]["parameter"], "")

    def test_unknown_param_limit_and_sort_are_refused_in_the_error_shape(self):
        for params, parameter in (({"iso3__in": "NPL"}, "iso3__in"), ({"limit": "101"}, "limit"), ({"sort": "id"}, "sort")):
            with self.subTest(params=params):
                response = get(client_id=CLIENT, **params)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.data["errors"][0]["parameter"], parameter)

    def test_gzip(self):
        response = get(gzip_accepted=True, client_id=CLIENT, limit=100)
        self.assertEqual(response["Content-Encoding"], "gzip")
        self.assertEqual(json.loads(gzip.decompress(response.content))["count"], 30)


class TestExternalSchema(SimpleTestCase):
    def test_client_id_and_page_metadata_are_documented(self):
        generator = SchemaGenerator(patterns=[path("external-api/v2/displacements/", list_view)])
        schema = generator.get_schema(request=None, public=True)
        operation = schema["paths"]["/external-api/v2/displacements/"]["get"]
        parameters = {parameter["name"]: parameter for parameter in operation["parameters"]}
        self.assertTrue(parameters["client_id"]["required"])
        self.assertEqual(set(parameters), {"client_id", "iso3", "sort", "limit", "offset"})
        cause = schema["components"]["schemas"]["Displacement"]["properties"]["cause"]
        # drf-spectacular moves a shared enum into a component and references it.
        ref = cause.get("$ref") or cause["allOf"][0]["$ref"]
        enum_schema = schema["components"]["schemas"][ref.rsplit("/", 1)[-1]]
        self.assertEqual(enum_schema["enum"], ["CONFLICT", "DISASTER"])
        page_schema = schema["components"]["schemas"]["PaginatedDisplacementList"]
        self.assertIn("generated_at", page_schema["properties"])


class TestNotFound(SimpleTestCase):
    def test_unmatched_v2_path_is_a_404_in_the_error_shape(self):
        for method in ("get", "post", "options"):
            with self.subTest(method=method):
                response = getattr(self.client, method)("/external-api/v2/no-such-endpoint/")
                self.assertEqual(response.status_code, 404)
                self.assertEqual(
                    response.json(), {"errors": [{"parameter": "", "message": "No endpoint matches this path."}]}
                )
