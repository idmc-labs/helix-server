"""A client sending `Accept-Encoding: gzip` gets a compressed body, except where it is already compressed."""

import gzip
import json

from django.http import HttpResponse
from django.test import SimpleTestCase
from rest_framework import viewsets
from rest_framework.response import Response
from rest_framework.test import APIRequestFactory
from rest_framework.views import APIView

from apps.external.compression import GZipMixin

ROWS = [{"iso3": "NPL", "idps": index} for index in range(200)]
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


class ListView(GZipMixin, APIView):
    authentication_classes = []
    permission_classes = []

    def get(self, request):
        return Response({"results": ROWS})


class ExcelView(GZipMixin, APIView):
    authentication_classes = []
    permission_classes = []

    def get(self, request):
        return HttpResponse(b"PK" + b"\0" * 2000, content_type=XLSX)


class TinyView(GZipMixin, APIView):
    authentication_classes = []
    permission_classes = []

    def get(self, request):
        return Response({"ok": True})


class ListViewSet(GZipMixin, viewsets.ViewSet):
    authentication_classes = []
    permission_classes = []

    def list(self, request):
        return Response({"results": ROWS})


def get(view, gzip_accepted=True):
    headers = {"HTTP_ACCEPT_ENCODING": "gzip, deflate"} if gzip_accepted else {}
    response = view(APIRequestFactory().get("/", **headers))
    if hasattr(response, "render"):
        response.render()
    return response


class TestGZip(SimpleTestCase):
    def test_json_is_compressed_when_accepted(self):
        response = get(ListView.as_view())
        self.assertEqual(response["Content-Encoding"], "gzip")
        self.assertIn("Accept-Encoding", response["Vary"])
        self.assertEqual(json.loads(gzip.decompress(response.content)), {"results": ROWS})

    def test_not_compressed_when_not_accepted(self):
        response = get(ListView.as_view(), gzip_accepted=False)
        self.assertFalse(response.has_header("Content-Encoding"))
        self.assertEqual(json.loads(response.content), {"results": ROWS})

    def test_excel_is_not_compressed_again(self):
        response = get(ExcelView.as_view())
        self.assertFalse(response.has_header("Content-Encoding"))
        self.assertTrue(response.content.startswith(b"PK"))

    def test_tiny_body_is_left_alone(self):
        self.assertFalse(get(TinyView.as_view()).has_header("Content-Encoding"))

    def test_viewset_is_compressed_and_keeps_its_view_attributes(self):
        view = ListViewSet.as_view({"get": "list"})
        self.assertIs(view.cls, ListViewSet)
        self.assertEqual(view.actions, {"get": "list"})
        self.assertEqual(get(view)["Content-Encoding"], "gzip")

    def test_v1_view_is_not_compressed(self):
        class V1View(APIView):
            authentication_classes = []
            permission_classes = []

            def get(self, request):
                return Response({"results": ROWS})

        self.assertFalse(get(V1View.as_view()).has_header("Content-Encoding"))
