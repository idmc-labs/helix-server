"""`sort`: keys come only from the view's `sort_fields`, unknown keys are refused, and the sort is total."""

from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase
from rest_framework import generics
from rest_framework.exceptions import ValidationError
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory

from apps.country.models import Country
from apps.external.exceptions import ErrorShapeMixin
from apps.external.filters import SortFilter
from apps.external.paginations import StrictLimitOffsetPagination


class CountryView(ErrorShapeMixin, generics.ListAPIView):
    queryset = Country.objects.all()
    pagination_class = StrictLimitOffsetPagination
    filter_backends = [SortFilter]
    authentication_classes = []
    permission_classes = []
    sort_fields = {"iso3": "iso3", "country_name": "idmc_short_name"}


def order_by(view_class=CountryView, **params):
    view = view_class()
    view.request = Request(APIRequestFactory().get("/", params))
    view.format_kwarg = None
    queryset = SortFilter().filter_queryset(view.request, view.get_queryset(), view)
    return list(queryset.query.order_by)


class TestSortFilter(SimpleTestCase):
    def test_key_maps_to_its_source_and_gets_a_tiebreak(self):
        self.assertEqual(order_by(sort="country_name"), ["idmc_short_name", "id"])

    def test_descending_and_several_keys(self):
        self.assertEqual(order_by(sort="-iso3,country_name"), ["-iso3", "idmc_short_name", "id"])

    def test_no_sort_still_total(self):
        self.assertEqual(order_by(), ["id"])

    def test_list_form_of_sort_fields(self):
        class View(CountryView):
            sort_fields = ["iso3"]

        self.assertEqual(order_by(View, sort="-iso3"), ["-iso3", "id"])

    def test_unknown_key_is_refused(self):
        for value in ("id", "idmc_short_name", "-bogus", "iso3,", "iso3__in"):
            with self.subTest(sort=value), self.assertRaises(ValidationError) as ctx:
                order_by(sort=value)
            self.assertIn("sort", ctx.exception.detail)

    def test_ordering_param_is_not_read(self):
        # `ordering` is not a sort parameter in v2; refusing it as unknown is the strict-params step.
        self.assertEqual(order_by(ordering="-iso3"), ["id"])

    def test_view_without_sort_fields_is_misconfigured(self):
        class View(CountryView):
            sort_fields = None

        with self.assertRaises(ImproperlyConfigured):
            order_by(View, sort="iso3")

    def test_error_shape(self):
        response = CountryView.as_view()(APIRequestFactory().get("/", {"sort": "bogus"}))
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.data,
            {"errors": [{"parameter": "sort", "message": "Invalid sort key: 'bogus'. Accepted keys: country_name, iso3."}]},
        )

    def test_schema_lists_accepted_keys(self):
        (parameter,) = SortFilter().get_schema_operation_parameters(CountryView())
        self.assertEqual(parameter["name"], "sort")
        self.assertIn("Accepted keys: country_name, iso3.", parameter["description"])
