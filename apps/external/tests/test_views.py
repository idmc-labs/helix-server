"""An unknown query parameter is refused with 400 naming it; `format` is refused on a list."""

from django.test import SimpleTestCase
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import generics
from rest_framework.exceptions import ValidationError
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory

from apps.external.exceptions import ErrorShapeMixin
from apps.external.filters import ContainsFilter, Iso3Filter, SortFilter, StrictFilterSet
from apps.external.paginations import StrictLimitOffsetPagination
from apps.external.views import StrictQueryParamsMixin
from apps.gidd.models import GiddEventDisplacement


class EventFilterSet(StrictFilterSet):
    iso3 = Iso3Filter()
    event_name = ContainsFilter(field_name="event_name")

    class Meta:
        model = GiddEventDisplacement
        fields = ()


class EventView(ErrorShapeMixin, StrictQueryParamsMixin, generics.ListAPIView):
    queryset = GiddEventDisplacement.objects.all()
    filterset_class = EventFilterSet
    filter_backends = [DjangoFilterBackend, SortFilter]
    pagination_class = StrictLimitOffsetPagination
    sort_fields = ["iso3"]
    authentication_classes = []
    permission_classes = []


def check(view_class=EventView, **params):
    view = view_class()
    view.check_query_params(Request(APIRequestFactory().get("/", params)))


def get(**params):
    return EventView.as_view()(APIRequestFactory().get("/", params))


class TestStrictQueryParams(SimpleTestCase):
    def test_declared_params_are_accepted(self):
        check(iso3="NPL", event_name="flood", sort="-iso3", limit="10", offset="0", client_id="abc")

    def test_allowed_set_comes_from_the_view(self):
        self.assertEqual(
            EventView().get_allowed_query_params(),
            {"iso3", "event_name", "sort", "limit", "offset", "client_id"},
        )

    def test_unknown_param_is_refused_naming_it(self):
        response = get(iso3__in="NPL")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data, {"errors": [{"parameter": "iso3__in", "message": "Unknown parameter."}]})

    def test_every_unknown_param_is_reported(self):
        with self.assertRaises(ValidationError) as ctx:
            check(ordering="iso3", hazard_type__in="1", iso3="NPL")
        self.assertEqual(set(ctx.exception.detail), {"ordering", "hazard_type__in"})

    def test_format_is_refused_on_a_list(self):
        for value in ("json", "xlsx", "bogus"):
            with self.subTest(format=value):
                response = get(format=value)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(
                    response.data,
                    {
                        "errors": [
                            {"parameter": "format", "message": "Not accepted here: only export endpoints take `format`."}
                        ]
                    },
                )

    def test_extra_query_params_are_accepted(self):
        class ExportView(EventView):
            extra_query_params = ("format",)

        check(ExportView, format="xlsx")

    def test_view_without_filters_or_paging(self):
        class BareView(StrictQueryParamsMixin, generics.ListAPIView):
            filter_backends = []
            pagination_class = None

        self.assertEqual(BareView().get_allowed_query_params(), {"client_id"})
