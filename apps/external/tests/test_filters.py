"""v2 query parameters: `sort` bounded by the view's `sort_fields`, and filters named after their field."""

from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import generics
from rest_framework.exceptions import ValidationError
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory

from apps.country.models import Country
from apps.external.exceptions import ErrorShapeMixin
from apps.external.filters import ContainsFilter, Iso3Filter, KeyFilter, MultiValueFilter, SortFilter, StrictFilterSet
from apps.external.paginations import StrictLimitOffsetPagination
from apps.gidd.enums import CRISIS_TYPE_PUBLIC
from apps.gidd.models import GiddEventDisplacement, ReleaseMetadata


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


class EventFilterSet(StrictFilterSet):
    iso3 = Iso3Filter()
    event_name = ContainsFilter(field_name="event_name")
    hazard_type = MultiValueFilter(field_name="hazard_type")

    class Meta:
        model = GiddEventDisplacement
        fields = ()


def where(**params):
    filterset = EventFilterSet(params, queryset=GiddEventDisplacement.objects.all())
    assert filterset.is_valid(), filterset.errors
    return filterset.qs.query.where


def lookups(**params):
    return {
        (node.lhs.target.name, node.lookup_name, tuple(node.rhs) if isinstance(node.rhs, (list, tuple)) else node.rhs)
        for node in where(**params).children
    }


class TestStrictFilterSet(SimpleTestCase):
    def test_parameters_are_bare_field_names(self):
        self.assertEqual(set(EventFilterSet.base_filters), {"iso3", "event_name", "hazard_type"})

    def test_suffixed_declared_name_is_refused(self):
        with self.assertRaisesMessage(ImproperlyConfigured, "hazard_type__in"):
            type(
                "Bad",
                (StrictFilterSet,),
                {"hazard_type__in": MultiValueFilter(field_name="hazard_type"), "__module__": __name__},
            )

    def test_meta_fields_lookup_is_refused(self):
        meta = type("Meta", (), {"model": GiddEventDisplacement, "fields": {"iso3": ["in"]}})
        with self.assertRaisesMessage(ImproperlyConfigured, "iso3__in"):
            type("Bad", (StrictFilterSet,), {"Meta": meta, "__module__": __name__})

    def test_multi_value_filter(self):
        self.assertEqual(lookups(hazard_type="1, 2,,"), {("hazard_type", "in", (1, 2))})

    def test_value_the_column_cannot_hold_is_refused(self):
        with self.assertRaises(ValidationError) as ctx:
            where(hazard_type="FLOOD")
        self.assertIn("hazard_type", ctx.exception.detail)

    def test_iso3_any_case_several_codes(self):
        self.assertEqual(lookups(iso3="npl,Ind"), {("iso3", "in", ("NPL", "IND"))})

    def test_event_name_matches_part(self):
        self.assertEqual(lookups(event_name="flood"), {("event_name", "icontains", "flood")})

    def test_empty_values_are_no_filter(self):
        self.assertEqual(where(iso3="", hazard_type=",", event_name="").children, [])


class KeyFilterSet(StrictFilterSet):
    cause = KeyFilter(keys=CRISIS_TYPE_PUBLIC)
    causes = KeyFilter(field_name="cause", keys=CRISIS_TYPE_PUBLIC, multiple=True)
    release_environment = KeyFilter(keys=ReleaseMetadata.ReleaseEnvironment, method="capture")
    hazard = KeyFilter(field_name="hazard_type", keys=lambda: {"FLOOD": 7, "STORM": 8})

    class Meta:
        model = GiddEventDisplacement
        fields = ()

    def capture(self, qs, name, value):
        self.captured = value
        return qs


def key_filterset(**params):
    filterset = KeyFilterSet(params, queryset=GiddEventDisplacement.objects.all())
    return filterset


def key_lookups(**params):
    filterset = key_filterset(**params)
    assert filterset.is_valid(), filterset.errors
    return {
        (node.lhs.target.name, node.lookup_name, tuple(node.rhs) if isinstance(node.rhs, (list, tuple)) else node.rhs)
        for node in filterset.qs.query.where.children
    }


class TestKeyFilter(SimpleTestCase):
    def test_key_in_any_case_matches_stored_value(self):
        for value in ("DISASTER", "disaster", "Disaster"):
            with self.subTest(cause=value):
                self.assertEqual(key_lookups(cause=value), {("cause", "exact", CRISIS_TYPE_PUBLIC.DISASTER.value)})

    def test_multiple_keys(self):
        self.assertEqual(
            key_lookups(causes="conflict, DISASTER"),
            {("cause", "in", (CRISIS_TYPE_PUBLIC.CONFLICT.value, CRISIS_TYPE_PUBLIC.DISASTER.value))},
        )

    def test_method_receives_canonical_key(self):
        filterset = key_filterset(release_environment="pre_release")
        self.assertTrue(filterset.is_valid(), filterset.errors)
        filterset.qs
        self.assertEqual(filterset.captured, "PRE_RELEASE")

    def test_keys_read_from_a_callable(self):
        self.assertEqual(key_lookups(hazard="flood"), {("hazard_type", "exact", 7)})

    def test_unknown_key_is_refused(self):
        filterset = key_filterset(cause="other", causes="conflict,nope")
        self.assertFalse(filterset.is_valid())
        self.assertEqual(filterset.errors["cause"], ["Invalid value 'other'. Accepted values: CONFLICT, DISASTER."])
        self.assertEqual(filterset.errors["causes"], ["Invalid value 'nope'. Accepted values: CONFLICT, DISASTER."])

    def test_empty_is_no_filter(self):
        self.assertEqual(key_lookups(cause="", causes=","), set())

    def test_help_text_lists_static_keys(self):
        self.assertEqual(
            KeyFilterSet.base_filters["cause"].extra["help_text"], "One of: CONFLICT, DISASTER, in any letter case."
        )
        self.assertNotIn("help_text", KeyFilterSet.base_filters["hazard"].extra)

    def test_error_shape_through_a_view(self):
        class View(ErrorShapeMixin, generics.ListAPIView):
            queryset = GiddEventDisplacement.objects.all()
            filterset_class = KeyFilterSet
            filter_backends = [DjangoFilterBackend]
            authentication_classes = []
            permission_classes = []

        response = View.as_view()(APIRequestFactory().get("/", {"cause": "other"}))
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.data,
            {"errors": [{"parameter": "cause", "message": "Invalid value 'other'. Accepted values: CONFLICT, DISASTER."}]},
        )
