import typing

import django_filters
from django import forms
from django.db import models
from rest_framework import serializers

from apps.crisis.enums import CrisisTypeGrapheneEnum
from apps.crisis.models import Crisis
from apps.entry.enums import FigureCategoryTypeEnum
from apps.entry.models import ExternalApiDump
from utils.filters import (
    IDListFilter,
    MultipleInputFilter,
    SimpleInputFilter,
    StringListFilter,
    generate_type_for_filter_set,
)

from .models import (
    GiddDisplacement,
    GiddEventDisplacement,
    GiddRelease,
    PublicFigureAnalysis,
    ReleaseMetadata,
    StatusLog,
)


def get_name_choices(enum_class) -> typing.List[typing.Tuple[str, str]]:
    return [(i.name, i.label) for i in enum_class] + [(i.name.lower(), i.label) for i in enum_class]


def clean_release_environment(value: typing.Optional[str]) -> str:
    """The release environment a request reads. Absent or null means RELEASE.

    Matched without regard to case, which is what both surfaces have always accepted. Anything
    unrecognised is refused rather than served as RELEASE: a near miss like `PRE-RELEASE` otherwise
    returns release-year data under a 200, which reads as an answer to the question that was asked.
    """
    if not value:
        return ReleaseMetadata.ReleaseEnvironment.RELEASE.name
    for environment in ReleaseMetadata.ReleaseEnvironment:
        if value.lower() == environment.name.lower():
            return environment.name
    expected = ", ".join(environment.name for environment in ReleaseMetadata.ReleaseEnvironment)
    raise serializers.ValidationError(f"Invalid release environment '{value}'. Expected one of: {expected}.")


class YearFilter(django_filters.NumberFilter):
    """A calendar year argument.

    `NumberFilter`'s decimal field publishes `Float` and accepts a fraction. IDP stock is selected
    by year EQUALITY, so `endYear: 2023.5` returns a full new-displacement sum beside a zero stock.
    """

    field_class = forms.IntegerField


class ValidatedYearFilterSet:
    """Refuses a year argument that is not a positive whole number.

    The bound cannot live on the form field: django-filter drops a field failing form validation
    from `cleaned_data`, so on the GraphQL surface -- which does not run DRF's filterset validation
    -- an out-of-range year would be ignored rather than reported.

    Mix in FIRST, ahead of the FilterSet.
    """

    def filter_queryset(self, queryset):
        for name, value in self.form.cleaned_data.items():
            if value is not None and isinstance(self.filters.get(name), YearFilter) and value < 1:
                raise serializers.ValidationError(f"'{name}' must be a positive year, got {value}.")
        return super().filter_queryset(queryset)


class ReleaseMetadataFilter(ValidatedYearFilterSet, django_filters.FilterSet):
    release_environment = django_filters.ChoiceFilter(
        method="no_op",
        choices=get_name_choices(ReleaseMetadata.ReleaseEnvironment),
    )

    CUSTOM_HELP_TEXT = {"iso3": "Filter by ISO 3166-1 alpha-3 code"}

    @classmethod
    def filter_for_field(cls, f, name, lookup_expr):
        filter = super().filter_for_field(f, name, lookup_expr)
        if custom_help_text := cls.CUSTOM_HELP_TEXT.get(f.name, None):
            filter.extra["help_text"] = custom_help_text
        return filter

    def no_op(self, qs, name, value):
        return qs

    def get_release_metadata(self):
        release_meta_data = ReleaseMetadata.objects.last()
        if not release_meta_data:
            raise serializers.ValidationError("Release metadata is not configured.")
        return release_meta_data

    def filter_release_environment(self, qs, value):
        release_meta_data = self.get_release_metadata()
        if value.lower() == ReleaseMetadata.ReleaseEnvironment.PRE_RELEASE.name.lower():
            return qs.filter(year__lte=release_meta_data.pre_release_year)
        return qs.filter(year__lte=release_meta_data.release_year)

    @property
    def qs(self):
        qs = super().qs
        # Validated here rather than by the declared `ChoiceFilter`, which never runs: this
        # property reads `self.data` directly and so bypasses form cleaning.
        release_environment_name = clean_release_environment(self.data.get("release_environment"))
        qs = self.filter_release_environment(qs, release_environment_name)
        return qs


class ConflictStatisticsFilter(ReleaseMetadataFilter):
    start_year = YearFilter(method="filter_start_year")
    end_year = YearFilter(method="filter_end_year")
    countries_iso3 = StringListFilter(method="filter_countries_iso3")
    violence_types = IDListFilter(method="filter_violence_types")
    violence_sub_types = IDListFilter(method="filter_violence_sub_types")

    class Meta:
        model = GiddDisplacement
        fields = ()

    def filter_start_year(self, queryset, name, value):
        return queryset.filter(year__gte=value)

    def filter_end_year(self, queryset, name, value):
        return queryset.filter(year__lte=value)

    def filter_countries_iso3(self, queryset, name, value):
        return queryset.filter(iso3__in=value)

    def filter_violence_types(self, queryset, name, value):
        return queryset.filter(violence__in=value)

    def filter_violence_sub_types(self, queryset, name, value):
        return queryset.filter(violence_sub_type__in=value)

    @property
    def qs(self):
        return super().qs.filter(cause=Crisis.CRISIS_TYPE.CONFLICT)


class DisasterStatisticsFilter(ReleaseMetadataFilter):
    hazard_categories = IDListFilter(method="filter_hazard_categories")
    hazard_sub_categories = IDListFilter(method="filter_hazard_sub_categories")
    hazard_types = IDListFilter(method="filter_hazard_types")
    hazard_sub_types = IDListFilter(method="filter_hazard_sub_types")
    start_year = YearFilter(method="filter_start_year")
    end_year = YearFilter(method="filter_end_year")
    countries_iso3 = StringListFilter(method="filter_countries_iso3")

    class Meta:
        model = GiddDisplacement
        fields = ()

    def filter_hazard_categories(self, queryset, name, value):
        return queryset.filter(hazard_category__in=value)

    def filter_hazard_sub_categories(self, queryset, name, value):
        return queryset.filter(hazard_sub_category__in=value)

    def filter_hazard_types(self, queryset, name, value):
        return queryset.filter(hazard_type__in=value)

    def filter_hazard_sub_types(self, queryset, name, value):
        return queryset.filter(hazard_sub_type__in=value)

    def filter_start_year(self, queryset, name, value):
        return queryset.filter(year__gte=value)

    def filter_end_year(self, queryset, name, value):
        return queryset.filter(year__lte=value)

    def filter_countries_iso3(self, queryset, name, value):
        return queryset.filter(iso3__in=value)

    @property
    def qs(self):
        return super().qs.filter(cause=Crisis.CRISIS_TYPE.DISASTER)


class GiddStatusLogFilter(django_filters.FilterSet):
    status = StringListFilter(method="filter_by_status")
    releases = IDListFilter(method="filter_releases")
    triggered_by = IDListFilter(method="filter_triggered_by")
    triggered_at = django_filters.DateFilter(field_name="triggered_at", lookup_expr="date")

    class Meta:
        model = StatusLog
        fields = ()

    def filter_by_status(self, qs, name, value):
        if value:
            if isinstance(value[0], int):
                # coming from saved query
                return qs.filter(status__in=value)
            return qs.filter(status__in=[StatusLog.Status.get(item).value for item in value])
        return qs

    def filter_releases(self, qs, name, value):
        return qs.filter(release__in=value)

    def filter_triggered_by(self, qs, name, value):
        if not value:
            return qs
        return qs.filter(triggered_by__in=value)


class GiddReleaseFilter(django_filters.FilterSet):
    search = django_filters.CharFilter(method="filter_search")
    is_live = django_filters.BooleanFilter()
    status = StringListFilter(method="filter_statuses")
    created_by = IDListFilter(method="filter_created_by")
    release_date = django_filters.DateFilter(field_name="release_date", lookup_expr="exact")
    release_date_after = django_filters.DateFilter(field_name="release_date", lookup_expr="gte")
    release_date_before = django_filters.DateFilter(field_name="release_date", lookup_expr="lte")

    class Meta:
        model = GiddRelease
        fields = ()

    def filter_search(self, qs, name, value):
        return qs.filter(models.Q(name__icontains=value) | models.Q(version__icontains=value))

    def filter_statuses(self, qs, name, value):
        if not value:
            return qs
        if isinstance(value[0], int):
            return qs.filter(status__in=value)
        return qs.filter(status__in=[GiddRelease.Status.get(item).value for item in value])

    def filter_created_by(self, qs, name, value):
        if not value:
            return qs
        return qs.filter(created_by__in=value)


class UpdatedDisplacementExportFilter(django_filters.FilterSet):
    """Filters `displacement_aggregates` rows; every field is a column of the aggregate."""

    iso3_in = StringListFilter(field_name="iso3", lookup_expr="in")
    year_gte = YearFilter(field_name="year", lookup_expr="gte")
    year_lte = YearFilter(field_name="year", lookup_expr="lte")
    cause_in = MultipleInputFilter(CrisisTypeGrapheneEnum, method="filter_cause_in")

    def filter_cause_in(self, qs, name, value):
        if not value:
            return qs
        if isinstance(value[0], int):
            return qs.filter(cause__in=value)
        return qs.filter(cause__in=[Crisis.CRISIS_TYPE.get(item).value for item in value])


class PublicFigureAnalysisFilter(ReleaseMetadataFilter):
    # Both columns are EnumFields, i.e. integer columns: a raw name reaches the ORM as a string
    # and `int("CONFLICT")` raises. An enum input also rejects unknown members before the ORM.
    figure_cause = SimpleInputFilter(CrisisTypeGrapheneEnum, field_name="figure_cause")
    figure_category = SimpleInputFilter(FigureCategoryTypeEnum, field_name="figure_category")

    class Meta:
        model = PublicFigureAnalysis
        # `iso3` and `year` only. The list forms of both were also declared, which made two ways to
        # ask one question, and the year list arrived typed as `[ID!]` -- a year is not an id.
        # Unlike the filtersets that carry `countries_iso3` as their only country filter, this one
        # already had the scalar.
        fields = {
            "iso3": ["exact"],
            "year": ["exact"],
        }


class GiddEventDisplacementFilter(ReleaseMetadataFilter):
    # A ChoiceFilter is unsafe here: django-filter drops a field that fails form validation from
    # `cleaned_data`, so an unknown cause is silently ignored and every row comes back.
    cause = SimpleInputFilter(CrisisTypeGrapheneEnum, field_name="cause")
    countries_iso3 = StringListFilter(method="filter_countries_iso3")
    start_year = YearFilter(method="filter_start_year")
    end_year = YearFilter(method="filter_end_year")
    hazard_categories = IDListFilter(method="filter_hazard_categories")
    hazard_sub_categories = IDListFilter(method="filter_hazard_sub_categories")
    hazard_types = IDListFilter(method="filter_hazard_types")
    hazard_sub_types = IDListFilter(method="filter_hazard_sub_types")
    violence_types = IDListFilter(method="filter_violence_types")
    violence_sub_types = IDListFilter(method="filter_violence_sub_types")
    event_name = django_filters.CharFilter(method="filter_event_name")
    events = IDListFilter(method="filter_events")

    class Meta:
        model = GiddEventDisplacement
        fields = {}

    def filter_countries_iso3(self, queryset, name, value):
        return queryset.filter(iso3__in=value)

    def filter_start_year(self, queryset, name, value):
        return queryset.filter(year__gte=value)

    def filter_end_year(self, queryset, name, value):
        return queryset.filter(year__lte=value)

    def filter_hazard_categories(self, queryset, name, value):
        return queryset.filter(hazard_category__in=value)

    def filter_hazard_sub_categories(self, queryset, name, value):
        return queryset.filter(hazard_sub_category__in=value)

    def filter_hazard_types(self, queryset, name, value):
        return queryset.filter(hazard_type__in=value)

    def filter_hazard_sub_types(self, queryset, name, value):
        return queryset.filter(hazard_sub_type__in=value)

    def filter_violence_types(self, queryset, name, value):
        return queryset.filter(violence__in=value)

    def filter_violence_sub_types(self, queryset, name, value):
        return queryset.filter(violence_sub_type__in=value)

    def filter_event_name(self, queryset, name, value):
        return queryset.filter(event_name__icontains=value)

    def filter_events(self, queryset, name, value):
        return queryset.filter(event_raw_id__in=value)


class GiddCountryDisplacementFilter(ReleaseMetadataFilter):
    # Scoping to one cause drops the other cause's rows before aggregation, so the country-years
    # that only carry the excluded cause fall out of the row filter and out of `total_count` --
    # which hiding the columns client-side cannot do.
    # A ChoiceFilter is unsafe here: django-filter drops a field that fails form validation from
    # `cleaned_data`, so an unknown cause is silently ignored and every row comes back.
    cause = SimpleInputFilter(CrisisTypeGrapheneEnum, field_name="cause")
    countries_iso3 = StringListFilter(method="filter_countries_iso3")
    start_year = YearFilter(method="filter_start_year")
    end_year = YearFilter(method="filter_end_year")

    class Meta:
        model = GiddDisplacement
        fields = {}

    def filter_countries_iso3(self, queryset, name, value):
        return queryset.filter(iso3__in=value)

    def filter_start_year(self, queryset, name, value):
        return queryset.filter(year__gte=value)

    def filter_end_year(self, queryset, name, value):
        return queryset.filter(year__lte=value)


# Gidd filtets to api type map
GIDD_TRACKING_FILTERS = {
    PublicFigureAnalysisFilter: ExternalApiDump.ExternalApiType.GIDD_PFA_GRAPHQL,
    DisasterStatisticsFilter: ExternalApiDump.ExternalApiType.GIDD_DISASTER_STAT_GRAPHQL,
    ConflictStatisticsFilter: ExternalApiDump.ExternalApiType.GIDD_CONFLICT_STAT_GRAPHQL,
    GiddEventDisplacementFilter: ExternalApiDump.ExternalApiType.GIDD_NEW_EVENTS_GRAPHQL,
}

GIDD_API_TYPE_MAP = {
    # WHY? https://github.com/eamigo86/graphene-django-extras/blob/master/graphene_django_extras/filters/filter.py#L29
    f"{prefix}{filter_class.__name__}": api_type
    for prefix in ["Graphene", ""]
    for filter_class, api_type in GIDD_TRACKING_FILTERS.items()
}


UpdatedDisplacementExportFilterDataType, UpdatedDisplacementExportFilterDataInputType = generate_type_for_filter_set(
    UpdatedDisplacementExportFilter,
    "gidd.schema.gidd_updated_displacements",
    "UpdatedDisplacementExportFilterDataType",
    "UpdatedDisplacementExportFilterDataInputType",
)
