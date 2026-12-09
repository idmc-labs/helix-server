"""An export answers by the state of its prepared file, and `format` picks the file type."""

from datetime import datetime, timezone
from unittest import mock

from django.core.files.storage import FileSystemStorage
from django.test import TestCase
from django.urls import path
from drf_spectacular.generators import SchemaGenerator
from rest_framework import serializers
from rest_framework.test import APIRequestFactory
from storages.backends.s3boto3 import S3Boto3Storage

from apps.entry.models import ExternalApiDump
from apps.external.exports import GEOJSON, JSON, XLSX, ExportFile, ExportMixin, ExportState
from apps.external.filters import Iso3Filter, StrictFilterSet
from apps.external.views import ExternalListViewSet
from apps.gidd.models import GiddDisplacement
from helix.caches import external_api_cache
from utils.factories import ClientFactory

CLIENT = "v2-export-client"
GENERATED_AT = datetime(2026, 12, 1, tzinfo=timezone.utc)
STORAGE = FileSystemStorage(base_url="/media/")


class DisplacementFilterSet(StrictFilterSet):
    iso3 = Iso3Filter()

    class Meta:
        model = GiddDisplacement
        fields = ()


class DisplacementSerializer(serializers.ModelSerializer):
    class Meta:
        model = GiddDisplacement
        fields = ("iso3", "year")


class DisplacementViewSet(ExportMixin, ExternalListViewSet):
    queryset = GiddDisplacement.objects.all()
    serializer_class = DisplacementSerializer
    filterset_class = DisplacementFilterSet
    sort_fields = ["year"]
    client_api_type = ExternalApiDump.ExternalApiType.GIDD_DISPLACEMENT_REST
    export_formats = (XLSX, GEOJSON)
    default_export_format = XLSX
    export_retry_after = 120

    # Set by each test: the file state the endpoint reports, and the arguments it was asked with.
    export_file = ExportFile(ExportState.READY, "exports/displacements.xlsx", GENERATED_AT)
    calls = []

    def get_export_storage(self):
        return STORAGE

    def get_export_file(self, export_format, filters):
        type(self).calls.append((export_format, filters))
        return self.export_file


class IduViewSet(DisplacementViewSet):
    export_formats = (JSON, XLSX, GEOJSON)
    default_export_format = JSON
    serves_previous_file = True


list_view = DisplacementViewSet.as_view({"get": "list"})
export_view = DisplacementViewSet.as_view({"get": "export"})
idu_export_view = IduViewSet.as_view({"get": "export"})


def get(view, export_file=None, **params):
    DisplacementViewSet.calls = []
    params.setdefault("client_id", CLIENT)
    with mock.patch.object(DisplacementViewSet, "export_file", export_file or DisplacementViewSet.export_file):
        response = view(APIRequestFactory().get("/", params))
    if hasattr(response, "render"):
        response.render()
    return response


class TestExport(TestCase):
    def setUp(self):
        ClientFactory.create(code=CLIENT, is_active=True)
        external_api_cache.set("client_ids", [CLIENT], None)

    def tearDown(self):
        external_api_cache.delete("client_ids")

    def test_ready_redirects_with_generated_at(self):
        response = get(export_view)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "http://testserver/media/exports/displacements.xlsx")
        self.assertEqual(response["X-Generated-At"], "2026-12-01T00:00:00+00:00")

    def test_format_absent_uses_default(self):
        get(export_view)
        self.assertEqual(DisplacementViewSet.calls[0][0], XLSX)
        get(idu_export_view)
        self.assertEqual(DisplacementViewSet.calls[0][0], JSON)

    def test_format_selects_offered_format_any_case(self):
        get(export_view, format="GeoJSON")
        self.assertEqual(DisplacementViewSet.calls[0][0], GEOJSON)

    def test_format_not_offered(self):
        response = get(export_view, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.data,
            {"errors": [{"parameter": "format", "message": "Invalid value 'json'. Accepted values: xlsx, geojson."}]},
        )

    def test_list_still_refuses_format(self):
        response = get(list_view, format="xlsx")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data["errors"][0]["parameter"], "format")

    def test_refuses_sort_limit_offset(self):
        response = get(export_view, sort="year", limit=10, offset=0)
        self.assertEqual(response.status_code, 400)
        self.assertEqual({error["parameter"] for error in response.data["errors"]}, {"sort", "limit", "offset"})
        self.assertIn("unpaged", response.data["errors"][0]["message"])

    def test_filters_validated_and_passed(self):
        get(export_view, iso3="npl,ind")
        self.assertEqual(DisplacementViewSet.calls[0][1], {"iso3": ["NPL", "IND"]})
        response = get(export_view, unknown="x")
        self.assertEqual(response.status_code, 400)

    def test_preparing_without_file_is_503(self):
        response = get(export_view, ExportFile(ExportState.PREPARING))
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response["Retry-After"], "120")
        self.assertEqual(response.data["errors"][0]["parameter"], "")

    def test_preparing_never_serves_previous_file_unless_allowed(self):
        previous = ExportFile(ExportState.PREPARING, "exports/old.xlsx", GENERATED_AT)
        self.assertEqual(get(export_view, previous).status_code, 503)
        response = get(idu_export_view, previous)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "http://testserver/media/exports/old.xlsx")
        self.assertEqual(response["X-Generated-At"], "2026-12-01T00:00:00+00:00")

    def test_failed_is_500(self):
        with self.assertLogs("apps.external.exports", "ERROR"):
            response = get(export_view, ExportFile(ExportState.FAILED))
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.data, {"errors": [{"parameter": "", "message": "A server error occurred."}]})

    def test_accept_header_for_file_type_does_not_fail(self):
        DisplacementViewSet.calls = []
        response = export_view(
            APIRequestFactory().get("/", {"client_id": CLIENT, "format": "xlsx"}, HTTP_ACCEPT=XLSX.content_type)
        )
        self.assertEqual(response.status_code, 302)

    def test_s3_signed_url_with_content_type(self):
        storage = mock.MagicMock(spec=S3Boto3Storage)
        storage.querystring_auth = False
        storage.url.return_value = "https://bucket/exports/displacements.xlsx?sig"
        with mock.patch.object(DisplacementViewSet, "get_export_storage", return_value=storage):
            response = get(export_view)
        self.assertEqual(response["Location"], "https://bucket/exports/displacements.xlsx?sig")
        storage.url.assert_called_once_with(
            "exports/displacements.xlsx",
            parameters={
                "ResponseContentDisposition": 'attachment; filename="displacements.xlsx"',
                "ResponseContentType": XLSX.content_type,
            },
        )

    def test_unregistered_client(self):
        self.assertEqual(get(export_view, client_id="nope").status_code, 403)


class TestExportSchema(TestCase):
    def test_documents_format_and_filters_but_not_sort_or_paging(self):
        patterns = [
            path("external-api/v2/displacements/", list_view),
            path("external-api/v2/displacements/export/", export_view),
        ]
        schema = SchemaGenerator(patterns=patterns).get_schema(request=None, public=True)
        operation = schema["paths"]["/external-api/v2/displacements/export/"]["get"]
        parameters = {parameter["name"]: parameter for parameter in operation["parameters"]}
        self.assertEqual(set(parameters), {"client_id", "format", "iso3"})
        self.assertEqual(parameters["format"]["schema"], {"type": "string", "enum": ["geojson", "xlsx"], "default": "xlsx"})
        self.assertEqual(set(operation["responses"]), {"302", "400", "403", "500", "503"})
        list_parameters = {p["name"] for p in schema["paths"]["/external-api/v2/displacements/"]["get"]["parameters"]}
        self.assertNotIn("format", list_parameters)
