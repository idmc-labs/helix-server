"""A2.1.4: per-version schemas, v1 route stability, and the docs version selector.

The external API serves two versions. v1 keeps its historical, unversioned
paths (public contract); v2 lives under ``/external-api/v2/``. Each version
publishes its own schema and no documentation page merges the two.
"""

from django.test import Client, TestCase
from django.urls import get_resolver, resolve, reverse

SWAGGER_URL = "/external-api/"
V1_SCHEMA_URL = "/external-api/api-schema/"
V2_SCHEMA_URL = "/external-api/api-schema/v2/"

# A representative slice of the v1 surface: (path, route name) as it existed
# before the versioning change. This is the public contract; if one of these
# moves or gets renamed, an external consumer breaks.
V1_ROUTE_CONTRACT = [
    ("/external-api/gidd/countries/", "countries-view-list"),
    ("/external-api/gidd/conflicts/", "conflicts-view-list"),
    ("/external-api/gidd/disasters/", "diasters-view-list"),
    ("/external-api/gidd/displacements/", "displacements-view-list"),
    ("/external-api/gidd/public-figure-analyses/", "public-figure-analysis-view-set-list"),
    ("/external-api/idus/last-180-days/", "idus-180-json-view"),
    ("/external-api/idus/last-180-days-excel/", "idus-180-excel-view"),
    ("/external-api/idus/last-180-days-geojson/", "idus-180-geojson-view"),
    ("/external-api/idus/all/", "idus-json-view"),
    ("/external-api/idus/all-excel/", "idus-excel-view"),
    ("/external-api/idus/all-geojson/", "idus-geojson-view"),
    ("/external-api/idus/all/disaster/", "idus-json-view"),
    ("/external-api/idus/all/disaster-excel/", "idus-excel-view"),
    ("/external-api/idus/all/disaster-geojson/", "idus-geojson-view"),
    ("/external-api/idus/references/", "idus-references-json-view"),
    (
        "/external-api/gidd/disaggregations/disaggregation-geojson/",
        "disaggregations-geojson-view",
    ),
    (
        "/external-api/gidd/disaggregations/disaggregation-export/",
        "disaggregations-export-view",
    ),
]


class V1RouteStabilityTests(TestCase):
    """v1 keeps its unversioned paths and route names (unchanged contract)."""

    def test_v1_routes_resolve_to_expected_names(self):
        for url, expected_name in V1_ROUTE_CONTRACT:
            with self.subTest(url=url):
                self.assertEqual(resolve(url).view_name, expected_name)

    def test_v2_is_namespaced(self):
        # v2 routes live in the "v2" namespace, so unnamespaced (v1) route
        # names can never reverse to a v2 path.
        self.assertIn("v2", get_resolver().namespace_dict)
        self.assertFalse(reverse("countries-view-list").startswith("/external-api/v2/"))


class SchemaSeparationTests(TestCase):
    def setUp(self):
        self.client = Client()

    def _schema(self, url):
        response = self.client.get(url, HTTP_ACCEPT="application/json")
        self.assertEqual(response.status_code, 200, response.content[:500])
        return response.json()

    def test_v1_schema_contains_only_v1_paths(self):
        schema = self._schema(V1_SCHEMA_URL)
        self.assertEqual(schema["info"]["version"], "v1")
        self.assertIn("get", schema["paths"]["/external-api/gidd/countries/"])
        self.assertIn("/external-api/idus/all/", schema["paths"])
        for path in schema["paths"]:
            self.assertFalse(
                path.startswith("/external-api/v2/"),
                f"v1 schema leaked a v2 path: {path}",
            )

    def test_v2_schema_is_scoped_to_v2(self):
        schema = self._schema(V2_SCHEMA_URL)
        self.assertEqual(schema["info"]["version"], "v2")
        for path in schema["paths"]:
            self.assertTrue(
                path.startswith("/external-api/v2/"),
                f"v2 schema leaked a v1 path: {path}",
            )
        # v2 has no endpoints yet; the contract under test is that the v1
        # surface is absent, which also holds while the v2 router is empty.
        self.assertNotIn("/external-api/gidd/countries/", schema["paths"])
        self.assertNotIn("/external-api/idus/all/", schema["paths"])

    def test_versions_have_separate_descriptions(self):
        v1 = self._schema(V1_SCHEMA_URL)
        v2 = self._schema(V2_SCHEMA_URL)
        self.assertNotEqual(v1["info"]["description"], v2["info"]["description"])
        self.assertNotEqual(v1["info"]["version"], v2["info"]["version"])

    def test_v1_schema_endpoint_is_unchanged(self):
        # The v1 schema URL itself is part of the published surface.
        self.assertEqual(resolve(V1_SCHEMA_URL).view_name, "schema")
        self.assertEqual(resolve(V2_SCHEMA_URL).view_name, "schema-v2")


class SwaggerVersionSelectorTests(TestCase):
    def setUp(self):
        self.client = Client()

    def test_swagger_page_contains_version_selector(self):
        response = self.client.get(SWAGGER_URL)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "api-version-selector")
        self.assertContains(response, "API v1 (stable)")
        self.assertContains(response, "API v2 (preview)")

    # escapejs() renders the schema URL as e.g. api-schema/v2/
    V1_SCHEMA_JS = "api\\u002Dschema/"
    V2_SCHEMA_JS = "api\\u002Dschema/v2/"

    def test_default_swagger_page_points_at_v1_schema(self):
        response = self.client.get(SWAGGER_URL)
        self.assertContains(response, self.V1_SCHEMA_JS)
        self.assertNotContains(response, self.V2_SCHEMA_JS)

    def test_v2_swagger_page_points_at_v2_schema(self):
        response = self.client.get(SWAGGER_URL, {"version": "v2"})
        self.assertContains(response, self.V2_SCHEMA_JS)

    def test_unknown_version_falls_back_to_v1(self):
        response = self.client.get(SWAGGER_URL, {"version": "v3"})
        self.assertContains(response, self.V1_SCHEMA_JS)
        self.assertNotContains(response, self.V2_SCHEMA_JS)


class RedocVersionTests(TestCase):
    def setUp(self):
        self.client = Client()

    # redoc.html renders {{ schema_url }} unescaped.
    V2_SCHEMA = "/external-api/api-schema/v2/"

    def test_redoc_default_serves_v1(self):
        response = self.client.get("/external-api/docs/redoc/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, V1_SCHEMA_URL)
        self.assertNotContains(response, self.V2_SCHEMA)

    def test_redoc_v2_route_serves_v2(self):
        response = self.client.get("/external-api/docs/redoc/v2/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.V2_SCHEMA)
