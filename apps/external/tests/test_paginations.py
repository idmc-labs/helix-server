"""Strict paging: `limit` defaults to 20, is capped at the GIDD page size, and a bad value is refused, never clamped."""

from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase, override_settings
from rest_framework.exceptions import ValidationError
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory

from apps.external.paginations import StrictLimitOffsetPagination
from apps.gidd.paginations import GiddLimitOffsetPagination

ROWS = list(range(250))


def paginate(paginator, **params):
    request = Request(APIRequestFactory().get("/", params))
    return paginator.paginate_queryset(ROWS, request)


class TestStrictLimitOffsetPagination(SimpleTestCase):
    def setUp(self):
        self.paginator = StrictLimitOffsetPagination()

    def test_default_limit_is_20(self):
        self.assertEqual(paginate(self.paginator), ROWS[:20])

    def test_limit_and_offset_are_applied(self):
        self.assertEqual(paginate(self.paginator, limit=5, offset=10), ROWS[10:15])

    def test_limit_at_bounds_is_accepted(self):
        self.assertEqual(len(paginate(self.paginator, limit=1)), 1)
        self.assertEqual(len(paginate(self.paginator, limit=100)), 100)

    def test_bad_limit_is_refused(self):
        for value in ("101", "1000", "0", "-1", "abc", "1.5", ""):
            with self.subTest(limit=value), self.assertRaises(ValidationError) as ctx:
                paginate(self.paginator, limit=value)
            self.assertIn("limit", ctx.exception.detail)

    def test_bad_offset_is_refused(self):
        for value in ("-1", "abc", "1.5", ""):
            with self.subTest(offset=value), self.assertRaises(ValidationError) as ctx:
                paginate(self.paginator, offset=value)
            self.assertIn("offset", ctx.exception.detail)

    def test_offset_past_the_end_returns_empty_page(self):
        self.assertEqual(paginate(self.paginator, offset=1000), [])

    @override_settings(GIDD_REST_MAX_PAGE_SIZE=5)
    def test_cap_follows_the_gidd_setting(self):
        self.assertEqual(len(paginate(self.paginator, limit=5)), 5)
        with self.assertRaises(ValidationError):
            paginate(self.paginator, limit=6)

    def test_envelope_has_no_last_updated(self):
        paginate(self.paginator)
        data = self.paginator.get_paginated_response([]).data
        self.assertEqual(list(data), ["count", "next", "previous", "results"])
        schema = self.paginator.get_paginated_response_schema({})
        self.assertNotIn("last_updated", schema["properties"])

    def test_schema_documents_bounds(self):
        params = {p["name"]: p["schema"] for p in self.paginator.get_schema_operation_parameters(view=None)}
        self.assertEqual(params["limit"], {"type": "integer", "minimum": 1, "maximum": 100, "default": 20})
        self.assertEqual(params["offset"], {"type": "integer", "minimum": 0, "default": 0})


class TestV1PaginationUnchanged(SimpleTestCase):
    """Guard: v1 still clamps silently, so the v2 behaviour has not leaked into it."""

    @override_settings(GIDD_REST_MAX_PAGE_SIZE=100)
    def test_v1_still_clamps(self):
        self.assertEqual(len(paginate(GiddLimitOffsetPagination(), limit=1000)), 100)


class TestPageMetadata(SimpleTestCase):
    class View:
        page_metadata_schema = {"generated_at": {"type": "string", "format": "date-time"}}

        def get_page_metadata(self):
            return {"generated_at": "2026-12-01T00:00:00Z"}

    def page(self, view):
        paginator = StrictLimitOffsetPagination()
        request = Request(APIRequestFactory().get("/", {}))
        paginator.paginate_queryset(ROWS, request, view=view)
        return paginator, paginator.get_paginated_response(ROWS[:20]).data

    def test_view_metadata_leads_the_page(self):
        _, data = self.page(self.View())
        self.assertEqual(list(data), ["generated_at", "count", "next", "previous", "results"])
        self.assertEqual(data["generated_at"], "2026-12-01T00:00:00Z")

    def test_view_without_metadata_adds_nothing(self):
        _, data = self.page(object())
        self.assertEqual(list(data), ["count", "next", "previous", "results"])

    def test_metadata_cannot_replace_paging_fields(self):
        class View:
            def get_page_metadata(self):
                return {"count": 0}

        with self.assertRaises(ImproperlyConfigured):
            self.page(View())

    def test_schema_documents_the_metadata(self):
        paginator = StrictLimitOffsetPagination()
        paginator.view = self.View()
        schema = paginator.get_paginated_response_schema({"type": "array"})
        self.assertEqual(list(schema["properties"])[0], "generated_at")
        self.assertIn("generated_at", schema["required"])

    def test_schema_without_metadata_is_unchanged(self):
        paginator = StrictLimitOffsetPagination()
        paginator.view = object()
        self.assertNotIn("generated_at", paginator.get_paginated_response_schema({"type": "array"})["properties"])
