import typing
from collections import OrderedDict
from datetime import datetime

from django.contrib.postgres.aggregates.general import StringAgg
from django.contrib.postgres.fields import ArrayField
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models, transaction
from django.db.models import Count, Exists, Max, OuterRef, Q, Subquery
from django.db.models.query import QuerySet
from django.db.models.sql.constants import LOUTER
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django_cte import CTEManager, With
from django_enumfield import enum

from apps.common.utils import EXTERNAL_ARRAY_SEPARATOR, EXTERNAL_TUPLE_SEPARATOR
from apps.contrib.models import ArchiveAbstractModel, MetaInformationAbstractModel, MetaInformationArchiveAbstractModel
from apps.crisis.models import Crisis
from apps.entry.models import Entry, Figure
from apps.users.enums import USER_ROLE
from apps.users.models import Portfolio, User
from utils.fields import generate_full_media_url


class GeographicalGroup(models.Model):
    # geographicalGroupList
    ORDERING_ALLOWLIST = frozenset(
        {
            "id",
            "name",
        }
    )

    name = models.CharField(verbose_name=_("Name"), max_length=256)

    def __str__(self):
        return self.name


class CountryRegion(models.Model):
    # countryRegionList
    ORDERING_ALLOWLIST = frozenset(
        {
            "id",
            "name",
        }
    )

    # NOTE: following are the figure disaggregation fields
    ND_CONFLICT_ANNOTATE = "total_flow_conflict"
    ND_DISASTER_ANNOTATE = "total_flow_disaster"
    IDP_CONFLICT_ANNOTATE = "total_stock_conflict"
    IDP_DISASTER_ANNOTATE = "total_stock_disaster"

    name = models.CharField(verbose_name=_("Name"), max_length=256)

    @classmethod
    def _total_figure_disaggregation_subquery(
        cls,
        figures=None,
        ignore_dates=False,
    ):
        """
        returns the subqueries for figures sum annotations
        """
        if figures is None:
            figures = Figure.objects.all()
        if ignore_dates:
            start_date = None
            end_date = None
        else:
            now = timezone.now()
            start_date = datetime(year=now.year, month=1, day=1)
            end_date = now.date()

        return {
            cls.ND_CONFLICT_ANNOTATE: models.Subquery(
                Figure.filtered_nd_figures(
                    figures.filter(
                        country__region=OuterRef("pk"),
                        role=Figure.ROLE.RECOMMENDED,
                        event__event_type=Crisis.CRISIS_TYPE.CONFLICT,
                    ),
                    # TODO: what about date range
                    start_date=start_date,
                    end_date=end_date,
                )
                .order_by()
                .values("country__region")
                .annotate(_total=models.Sum("total_figures"))
                .values("_total")[:1],
                output_field=models.IntegerField(),
            ),
            cls.ND_DISASTER_ANNOTATE: models.Subquery(
                Figure.filtered_nd_figures(
                    figures.filter(
                        country__region=OuterRef("pk"),
                        role=Figure.ROLE.RECOMMENDED,
                        event__event_type=Crisis.CRISIS_TYPE.DISASTER,
                    ),
                    # TODO: what about date range
                    start_date=start_date,
                    end_date=end_date,
                )
                .order_by()
                .values("country__region")
                .annotate(_total=models.Sum("total_figures"))
                .values("_total")[:1],
                output_field=models.IntegerField(),
            ),
            cls.IDP_CONFLICT_ANNOTATE: models.Subquery(
                Figure.filtered_idp_figures(
                    figures.filter(
                        country__region=OuterRef("pk"),
                        role=Figure.ROLE.RECOMMENDED,
                        event__event_type=Crisis.CRISIS_TYPE.CONFLICT,
                    ),
                    start_date=start_date,
                    end_date=end_date,
                )
                .order_by()
                .values("country__region")
                .annotate(_total=models.Sum("total_figures"))
                .values("_total")[:1],
                output_field=models.IntegerField(),
            ),
            cls.IDP_DISASTER_ANNOTATE: models.Subquery(
                Figure.filtered_idp_figures(
                    figures.filter(
                        country__region=OuterRef("pk"),
                        role=Figure.ROLE.RECOMMENDED,
                        event__event_type=Crisis.CRISIS_TYPE.DISASTER,
                    ),
                    start_date=start_date,
                    end_date=end_date,
                )
                .order_by()
                .values("country__region")
                .annotate(_total=models.Sum("total_figures"))
                .values("_total")[:1],
                output_field=models.IntegerField(),
            ),
        }

    def __str__(self):
        return self.name


class MonitoringSubRegion(models.Model):
    # monitoringSubRegionList
    ORDERING_ALLOWLIST = frozenset(
        {
            "id",
            "name",
        }
    )

    name = models.CharField(verbose_name=_("Name"), max_length=256)

    countries: models.QuerySet["Country"]

    @classmethod
    def get_excel_sheets_data(cls, user_id, filters):
        class DummyRequest:
            def __init__(self, user):
                self.user = user

        headers = OrderedDict(
            id="Region ID",
            country__monitoring_sub_region__name="Region name",
            regional_coordinator="Regional coordinator",
            user__full_name="Monitoring expert",
            countries_count="No. of countries",
            monitored_countries="Countries",
            monitored_iso3="ISO3",
        )

        portfolios = (
            Portfolio.objects.filter(role=USER_ROLE.MONITORING_EXPERT)
            .values(
                "user__full_name",
                "country__monitoring_sub_region__name",
            )
            .order_by(
                "country__monitoring_sub_region__name",
                "user__full_name",
            )
            .annotate(
                id=models.F("country__monitoring_sub_region__id"),
                monitored_countries=StringAgg(
                    "country__idmc_short_name",
                    EXTERNAL_ARRAY_SEPARATOR,
                ),
                monitored_iso3=StringAgg(
                    "country__iso3",
                    EXTERNAL_ARRAY_SEPARATOR,
                ),
                countries_count=Count("country"),
                regional_coordinator=Subquery(
                    Portfolio.objects.filter(
                        role=USER_ROLE.REGIONAL_COORDINATOR,
                        monitoring_sub_region=models.OuterRef("country__monitoring_sub_region"),
                    )
                    .values("monitoring_sub_region")
                    .annotate(
                        user_full_names=StringAgg(
                            "user__full_name",
                            EXTERNAL_TUPLE_SEPARATOR,
                        ),
                    )
                    .values("user_full_names")[:1],
                ),
            )
        )

        return {
            "headers": headers,
            "data": portfolios.values(*[header for header in headers.keys()]),
            "formulae": None,
            "transformer": None,
        }

    @property
    def unmonitored_countries_count(self) -> int:
        country_portfolios = Portfolio.objects.filter(
            role=USER_ROLE.MONITORING_EXPERT,
            country__isnull=False,
        ).values_list("country")
        q = self.countries.filter(~models.Q(id__in=country_portfolios))
        return q.count()

    @property
    def unmonitored_countries_names(self) -> str:
        country_portfolios = Portfolio.objects.filter(
            role=USER_ROLE.MONITORING_EXPERT,
            country__isnull=False,
        ).values_list("country")
        q = self.countries.filter(~models.Q(id__in=country_portfolios))
        return EXTERNAL_ARRAY_SEPARATOR.join(q.values_list("idmc_short_name", flat=True))

    @property
    def regional_coordinator(self) -> typing.Optional[Portfolio]:
        if Portfolio.objects.filter(monitoring_sub_region=self, role=USER_ROLE.REGIONAL_COORDINATOR).exists():
            return Portfolio.objects.get(monitoring_sub_region=self, role=USER_ROLE.REGIONAL_COORDINATOR)

    @property
    def monitoring_experts_count(self) -> int:
        return (
            Portfolio.objects.filter(
                monitoring_sub_region=self,
                role=USER_ROLE.MONITORING_EXPERT,
            )
            .values("user")
            .distinct()
            .count()
        )

    def __str__(self):
        return self.name


class CountrySubRegion(models.Model):
    name = models.CharField(verbose_name=_("Name"), max_length=256)

    def __str__(self):
        return self.name


class Country(models.Model):
    # countryList
    ORDERING_ALLOWLIST = frozenset(
        {
            "geographical_group__name",
            "id",
            "idmc_short_name",
            "region__name",
            "total_flow_conflict",
            "total_flow_disaster",
            "total_stock_conflict",
            "total_stock_disaster",
        }
    )

    GEOJSON_PATH = "geojsons"
    # NOTE: following are the figure disaggregation fields
    ND_CONFLICT_ANNOTATE = "total_flow_conflict"
    ND_DISASTER_ANNOTATE = "total_flow_disaster"
    IDP_CONFLICT_ANNOTATE = "total_stock_conflict"
    IDP_DISASTER_ANNOTATE = "total_stock_disaster"

    # CTEManager so the list queryset can render WITH clauses (used by the figure-count
    # ordering CTE in annotate_total_figure_disaggregation_via_cte), matching
    # Figure/Event/Crisis. Manager-only change (no migration).
    objects = CTEManager()

    name = models.CharField(verbose_name=_("Name"), max_length=256)
    geographical_group = models.ForeignKey(
        "GeographicalGroup", verbose_name=_("Geographical Group"), null=True, on_delete=models.SET_NULL
    )
    region = models.ForeignKey("CountryRegion", verbose_name=_("Region"), related_name="countries", on_delete=models.PROTECT)
    sub_region = models.ForeignKey(
        "CountrySubRegion", verbose_name=_("Sub Region"), null=True, related_name="countries", on_delete=models.PROTECT
    )
    monitoring_sub_region = models.ForeignKey(
        "MonitoringSubRegion",
        verbose_name=_("Monitoring Sub-Region"),
        null=True,
        related_name="countries",
        on_delete=models.PROTECT,
    )

    iso2 = models.CharField(verbose_name=_("ISO2"), max_length=4, null=True, blank=True)
    iso3 = models.CharField(verbose_name=_("ISO3"), max_length=5, null=True, blank=True)
    country_code = models.PositiveSmallIntegerField(verbose_name=_("Country Code"), null=True, blank=False)
    idmc_short_name = models.CharField(verbose_name=_("IDMC Short Name"), max_length=256, blank=False)
    idmc_full_name = models.CharField(verbose_name=_("IDMC Full Name"), max_length=256, null=True, blank=False)
    centroid = ArrayField(verbose_name=_("Centroid"), base_field=models.FloatField(blank=False), null=True)
    bounding_box = ArrayField(verbose_name=_("Bounding Box"), base_field=models.FloatField(blank=False), null=True)
    idmc_short_name_es = models.CharField(verbose_name=_("IDMC Short Name Es"), max_length=256, null=True)
    idmc_short_name_fr = models.CharField(verbose_name=_("IDMC Short Name Fr"), max_length=256, null=True)
    idmc_short_name_ar = models.CharField(verbose_name=_("IDMC Short Name Ar"), max_length=256, null=True)

    contextual_analyses: models.QuerySet["ContextualAnalysis"]
    summaries: models.QuerySet["Summary"]

    class Meta:
        indexes = [
            models.Index(fields=["idmc_short_name"]),
            models.Index(fields=["iso3"]),
        ]

    @classmethod
    def _total_figure_disaggregation_subquery(
        cls, figures=None, ignore_dates=False, start_date=None, end_date=None, year=None
    ):
        """
        returns the subqueries for figures sum annotations
        """
        if figures is None:
            figures = Figure.objects.all()
        if start_date is None and end_date is None:
            if year:
                start_date = datetime(year=int(year), month=1, day=1)
                end_date = datetime(year=int(year), month=12, day=31)
            else:
                start_date = datetime(year=timezone.now().year, month=1, day=1)
                end_date = datetime(year=timezone.now().year, month=12, day=31)
        if ignore_dates:
            start_date = None
            end_date = None

        return {
            cls.ND_CONFLICT_ANNOTATE: models.Subquery(
                Figure.filtered_nd_figures(
                    figures.filter(
                        country=OuterRef("pk"),
                        role=Figure.ROLE.RECOMMENDED,
                        event__event_type=Crisis.CRISIS_TYPE.CONFLICT,
                    ),
                    # TODO: what about date range
                    start_date=start_date,
                    end_date=end_date,
                )
                .order_by()
                .values("country")
                .annotate(_total=models.Sum("total_figures"))
                .values("_total")[:1],
                output_field=models.IntegerField(),
            ),
            cls.ND_DISASTER_ANNOTATE: models.Subquery(
                Figure.filtered_nd_figures(
                    figures.filter(
                        country=OuterRef("pk"),
                        role=Figure.ROLE.RECOMMENDED,
                        event__event_type=Crisis.CRISIS_TYPE.DISASTER,
                    ),
                    # TODO: what about date range
                    start_date=start_date,
                    end_date=end_date,
                )
                .order_by()
                .values("country")
                .annotate(_total=models.Sum("total_figures"))
                .values("_total")[:1],
                output_field=models.IntegerField(),
            ),
            cls.IDP_CONFLICT_ANNOTATE: models.Subquery(
                Figure.filtered_idp_figures(
                    figures.filter(
                        country=OuterRef("pk"),
                        role=Figure.ROLE.RECOMMENDED,
                        event__event_type=Crisis.CRISIS_TYPE.CONFLICT,
                    ),
                    start_date=start_date,
                    end_date=end_date,
                )
                .order_by()
                .values("country")
                .annotate(_total=models.Sum("total_figures"))
                .values("_total")[:1],
                output_field=models.IntegerField(),
            ),
            cls.IDP_DISASTER_ANNOTATE: models.Subquery(
                Figure.filtered_idp_figures(
                    figures.filter(
                        country=OuterRef("pk"),
                        role=Figure.ROLE.RECOMMENDED,
                        event__event_type=Crisis.CRISIS_TYPE.DISASTER,
                    ),
                    start_date=start_date,
                    end_date=end_date,
                )
                .order_by()
                .values("country")
                .annotate(_total=models.Sum("total_figures"))
                .values("_total")[:1],
                output_field=models.IntegerField(),
            ),
        }

    @classmethod
    def annotate_total_figure_disaggregation_via_cte(cls, queryset, keys=None, figures=None, start_date=None, end_date=None):
        """Set-based equivalent of `_total_figure_disaggregation_subquery`: one hash aggregation
        over `entry_figure` grouped by `country_id` (a direct FK — no join), LEFT-JOINed onto
        `queryset` under the same four field names (`total_{flow,stock}_{conflict,disaster}`),
        replacing four per-country correlated subqueries.

        `figures`/`start_date`/`end_date` default to all figures + the current year (the sort and
        dataloader paths). `aggregate_figures` passes the *filtered* figure queryset and its own
        date range so the scoped totals are one grouped scan instead of four correlated subqueries
        re-scanned per page row.

        Differs from event/crisis: direct FK (no two-hop join); a fixed end date (no per-row
        DESC-NULLS reference date, so no reference CTE); four counts split by `event__event_type`
        (CONFLICT/DISASTER) x category (flow/stock). Values match the subquery exactly (NULL
        year-difference excluded for ND; IDP keyed on the exact end date).
        """
        rec = Figure.ROLE.RECOMMENDED.value
        idps = Figure.FIGURE_CATEGORY_TYPES.IDPS.value
        nd = Figure.FIGURE_CATEGORY_TYPES.NEW_DISPLACEMENT.value
        conflict = Crisis.CRISIS_TYPE.CONFLICT.value
        disaster = Crisis.CRISIS_TYPE.DISASTER.value

        # Default to the current-year range (matches _total_figure_disaggregation_subquery when no
        # year / aggregate_figures is supplied); aggregate_figures passes its own bounds.
        if start_date is None and end_date is None:
            start_date = datetime(year=timezone.now().year, month=1, day=1)
            end_date = datetime(year=timezone.now().year, month=12, day=31)

        # Reuse Figure's canonical nd/idp date-predicate builders (category included) rather than
        # inlining the bounds. They omit a bound when it is None — the report scope passes only
        # end_date, leaving start_date None (no lower bound), exactly like the subquery path via
        # filtered_{nd,idp}_figures. (Inlining `start_date__gte=start_date` raised "Cannot use None
        # as a query value" on that scope.) year_difference is annotated on the base below.
        nd_q = Figure._nd_figures_q([nd], start_date, end_date)
        idp_q = Figure._idp_figures_q([idps], start_date, end_date, end_date_lookup="exact")

        # `figures` is the filtered aggregate_figures set when scoped; else all figures, optionally
        # narrowed to the dataloader's batch `keys` (index scan for a page vs a full-table hash
        # aggregate). The sort path passes neither and keeps the broad-scan plan.
        if figures is None:
            figures = Figure.objects.all() if keys is None else Figure.objects.filter(country__in=keys)
        # `role` is hoisted out of the four aggregate FILTERs into the scan: every total requires
        # RECOMMENDED, and with it in the WHERE the partial `WHERE role = 0` covering indexes are
        # provable, which they are not when the predicate lives only inside SUM(...) FILTER.
        # A country whose figures are all non-recommended drops out of the CTE instead of carrying
        # four NULLs; the LOUTER join below yields the same four NULLs either way.
        base = Figure.with_year_difference(figures).filter(role=rec)
        figure_count_cte = With(
            base.order_by()
            .values("country")
            .annotate(
                **{
                    cls.ND_CONFLICT_ANNOTATE: models.Sum(
                        "total_figures",
                        filter=nd_q & models.Q(role=rec, event__event_type=conflict),
                    ),
                    cls.ND_DISASTER_ANNOTATE: models.Sum(
                        "total_figures",
                        filter=nd_q & models.Q(role=rec, event__event_type=disaster),
                    ),
                    cls.IDP_CONFLICT_ANNOTATE: models.Sum(
                        "total_figures",
                        filter=idp_q & models.Q(role=rec, event__event_type=conflict),
                    ),
                    cls.IDP_DISASTER_ANNOTATE: models.Sum(
                        "total_figures",
                        filter=idp_q & models.Q(role=rec, event__event_type=disaster),
                    ),
                }
            )
            .values(
                "country",
                cls.ND_CONFLICT_ANNOTATE,
                cls.ND_DISASTER_ANNOTATE,
                cls.IDP_CONFLICT_ANNOTATE,
                cls.IDP_DISASTER_ANNOTATE,
            ),
            name="country_figure_count",
        )

        # queryset is a CTEQuerySet (Country.objects = CTEManager()), so the join renders
        # the WITH clause directly — same pattern as the event/crisis figure-count CTEs.
        return (
            figure_count_cte.join(queryset, id=figure_count_cte.col.country_id, _join_type=LOUTER)
            .with_cte(figure_count_cte)
            .annotate(
                **{
                    cls.ND_CONFLICT_ANNOTATE: getattr(figure_count_cte.col, cls.ND_CONFLICT_ANNOTATE),
                    cls.ND_DISASTER_ANNOTATE: getattr(figure_count_cte.col, cls.ND_DISASTER_ANNOTATE),
                    cls.IDP_CONFLICT_ANNOTATE: getattr(figure_count_cte.col, cls.IDP_CONFLICT_ANNOTATE),
                    cls.IDP_DISASTER_ANNOTATE: getattr(figure_count_cte.col, cls.IDP_DISASTER_ANNOTATE),
                }
            )
        )

    @classmethod
    def get_excel_sheets_data(cls, user_id, filters):
        from apps.country.filters import CountryFilter

        class DummyRequest:
            def __init__(self, user):
                self.user = user

        str_year = filters.get("year", "")
        headers = OrderedDict(
            id="ID",
            geographical_group__name="Geographical group",
            region__name="Region",
            sub_region__name="Sub region",
            name="Name",
            iso2="ISO2",
            iso3="ISO3",
            country_code="Country code",
            idmc_short_name="IDMC short name",
            idmc_full_name="IDMC full name",
            crises_count="Crises count",
            events_count="Events count",
            entries_count="Entries count",
            figures_count="Figures count",
            **{
                cls.IDP_DISASTER_ANNOTATE: f"IDPs disaster figure {str_year}",
                cls.ND_CONFLICT_ANNOTATE: f"ND conflict figure {str_year}",
                cls.IDP_CONFLICT_ANNOTATE: f"IDPs conflict figure {str_year}",
                cls.ND_DISASTER_ANNOTATE: f"ND disaster figure {str_year}",
            },
        )
        country_qs = CountryFilter(
            data=filters,
            request=DummyRequest(user=User.objects.get(id=user_id)),
        ).qs
        # The filter qs no longer annotates the figure disaggregation by default (it is
        # dataloader-resolved for the list); the excel export reads these columns
        # directly. When the export filter carries aggregate_figures the qs already
        # annotates them (dated to that aggregate), so only add the default (current-year)
        # annotation when it is absent, to avoid a duplicate-annotation conflict.
        if cls.IDP_DISASTER_ANNOTATE not in country_qs.query.annotations:
            country_qs = country_qs.annotate(**cls._total_figure_disaggregation_subquery())
        data = country_qs.annotate(
            crises_count=Count("crises", distinct=True),
            events_count=Count("events", distinct=True),
            # NOTE: Subquery was relatively faster than JOINs
            # entries_count=Count('events__entries', distinct=True),
            entries_count=models.Subquery(
                Entry.objects.filter(figures__country=OuterRef("pk"))
                .order_by()
                .values("figures__country")
                .annotate(_count=Count("figures__entry", distinct=True))
                .values("_count")[:1],
                output_field=models.IntegerField(),
            ),
            figures_count=models.Subquery(
                Figure.objects.filter(country=OuterRef("pk"))
                .order_by()
                .values("country")
                .annotate(_count=Count("pk"))
                .values("_count")[:1],
                output_field=models.IntegerField(),
            ),
            # contacts_count=Count('contacts', distinct=True),
            # operating_contacts_count=Count('operating_contacts', distinct=True),
        ).order_by("idmc_short_name")

        return {
            "headers": headers,
            "data": data.values(*[header for header in headers.keys()]),
            "formulae": None,
            "transformer": None,
        }

    @classmethod
    def geojson_path(cls, iso3):
        if iso3:
            return f"{cls.GEOJSON_PATH}/{iso3.upper()}.json"

    @classmethod
    def geojson_url(cls, iso3):
        if iso3:
            file_path = f"{cls.GEOJSON_PATH}/{iso3.upper()}.json"
            return generate_full_media_url(file_path)

    @property
    def entries(self) -> QuerySet:
        # Exists on the figures->event->countries path keeps one row per entry
        # (the path is to-many), so no .distinct() is needed.
        return Entry.objects.filter(Exists(Figure.objects.filter(entry_id=OuterRef("pk"), event__countries=self.pk)))

    @property
    def last_contextual_analysis(self):
        return self.contextual_analyses.last()

    @property
    def regional_coordinator(self) -> Portfolio:
        return self.monitoring_sub_region.regional_coordinator

    @property
    def monitoring_expert(self) -> typing.Optional[Portfolio]:
        return Portfolio.objects.filter(
            country=self,
            role=USER_ROLE.MONITORING_EXPERT,
        ).first()

    @property
    def last_summary(self):
        return self.summaries.last()

    def __str__(self):
        return self.name


class CountryPopulation(models.Model):
    country = models.ForeignKey("Country", verbose_name=_("Country"), related_name="populations", on_delete=models.CASCADE)
    population = models.PositiveIntegerField("Population")
    year = models.PositiveIntegerField(
        "Year",
        validators=[
            MinValueValidator(1800, "The date is invalid."),
            MaxValueValidator(9999, "The date is invalid."),
        ],
    )

    class Meta:
        unique_together = (("country", "year"),)


class ContextualAnalysis(MetaInformationArchiveAbstractModel, models.Model):
    # contextualAnalyses (nested on country)
    ORDERING_ALLOWLIST = frozenset(
        {
            "created_at",
            "id",
            "modified_at",
        }
    )

    country = models.ForeignKey(
        "Country", verbose_name=_("Country"), on_delete=models.CASCADE, related_name="contextual_analyses"
    )
    update = models.TextField(verbose_name=_("Update"), blank=False)
    publish_date = models.DateField(verbose_name=_("Published Date"), blank=True, null=True)
    crisis_type = enum.EnumField(Crisis.CRISIS_TYPE, verbose_name=_("Cause"), blank=True, null=True)


class Summary(MetaInformationArchiveAbstractModel, models.Model):
    # summaries (nested on country)
    ORDERING_ALLOWLIST = frozenset(
        {
            "created_at",
            "id",
            "modified_at",
        }
    )

    country = models.ForeignKey("Country", verbose_name=_("Country"), on_delete=models.CASCADE, related_name="summaries")
    summary = models.TextField(verbose_name=_("Summary"), blank=False)


class SaddPopulation(ArchiveAbstractModel, MetaInformationAbstractModel):
    class Sex(enum.Enum):
        BOTH = 0
        FEMALE = 1
        MALE = 2

        __labels__ = {
            BOTH: _("Both"),
            FEMALE: _("Female"),
            MALE: _("Male"),
        }

    # Age band -> single ages. 100 is the UN's open group "100+".
    AGE_BANDS = {
        "zero_to_four": range(0, 5),
        "five_to_eleven": range(5, 12),
        "twelve_to_seventeen": range(12, 18),
        "eighteen_to_fiftynine": range(18, 60),
        "sixty_plus": range(60, 101),
    }
    AGE_BAND_FIELDS = tuple(AGE_BANDS)

    ORDERING_ALLOWLIST = frozenset(
        {
            "country__idmc_short_name",
            "year",
            "sex",
            "id",
            "zero_to_four",
            "five_to_eleven",
            "twelve_to_seventeen",
            "eighteen_to_fiftynine",
            "sixty_plus",
        }
    )

    country = models.ForeignKey(
        "Country",
        verbose_name=_("Country"),
        related_name="sadd_populations",
        on_delete=models.PROTECT,
    )
    year = models.IntegerField(verbose_name=_("Year"))
    sex = enum.EnumField(Sex, verbose_name=_("Sex"))
    is_active = models.BooleanField(verbose_name=_("Is active?"), default=True)

    zero_to_four = models.IntegerField(verbose_name=_("0-4"))
    five_to_eleven = models.IntegerField(verbose_name=_("5-11"))
    twelve_to_seventeen = models.IntegerField(verbose_name=_("12-17"))
    eighteen_to_fiftynine = models.IntegerField(verbose_name=_("18-59"))
    sixty_plus = models.IntegerField(verbose_name=_("60+"))

    class Meta:
        permissions = (("upload_sadd_population", "Can upload SADD population data"),)
        constraints = [
            models.UniqueConstraint(
                fields=("country", "year", "sex"),
                condition=models.Q(is_active=True),
                name="unique_active_sadd_population",
            )
        ]

    def __str__(self):
        return f"PK:{self.pk}-Country:{self.country_id}-Year:{self.year}-Sex:{self.sex}"

    @property
    def total(self):
        """Sum of all age bands. Age-band columns are non-null, so this is always an int."""
        return sum(getattr(self, field) for field in self.AGE_BAND_FIELDS)

    @classmethod
    def get_excel_sheets_data(cls, user_id, filters):
        from apps.country.filters import SaddPopulationFilter

        class DummyRequest:
            def __init__(self, user):
                self.user = user

        qs = SaddPopulationFilter(
            data=filters,
            request=DummyRequest(user=User.objects.get(id=user_id)),
        ).qs

        headers = OrderedDict(
            country__iso3="ISO3",
            country__region__name="Region Name",
            country__idmc_short_name="Country",
            year="Year",
            sex="Sex",
            is_active="Is active",
            zero_to_four="0-4",
            five_to_eleven="5-11",
            twelve_to_seventeen="12-17",
            eighteen_to_fiftynine="18-59",
            sixty_plus="60+",
        )
        values = qs.order_by("country__idmc_short_name", "year", "sex").values(*headers.keys())

        def transformer(datum):
            sex = SaddPopulation.Sex.get(datum.get("sex"))

            return {
                **datum,
                "sex": getattr(sex, "label", None),
            }

        return {
            "headers": headers,
            "data": values,
            "formulae": None,
            "transformer": transformer,
        }


class HouseholdSize(ArchiveAbstractModel, MetaInformationAbstractModel):
    # householdSizeList
    ORDERING_ALLOWLIST = frozenset(
        {
            "country",
            "created_at",
            "id",
            "modified_at",
            "reference_date",
            "size",
            "year",
        }
    )

    class GAP_FILLING_METHOD(enum.Enum):
        EXACT_YEAR = 0
        BACKWARD_FILLING = 1
        FORWARD_FILLING = 2

        __labels__ = {
            EXACT_YEAR: _("Exact year"),
            BACKWARD_FILLING: _("Backward filling"),
            FORWARD_FILLING: _("Forward filling"),
        }

    country = models.ForeignKey("Country", related_name="household_sizes", on_delete=models.CASCADE)
    year = models.PositiveSmallIntegerField(verbose_name=_("Year"))
    size = models.FloatField(
        verbose_name=_("Size"), default=1.0, validators=[MinValueValidator(0, message="Should be positive")]
    )

    data_source_category = models.CharField(verbose_name=_("Data Source Category"), max_length=255)
    source = models.CharField(verbose_name=_("Source"), max_length=255)
    # FIXME: use the correct field type :: models.URLField()
    source_link = models.CharField(verbose_name=_("Source Link"), max_length=2000, blank=True, null=True)
    notes = models.TextField(verbose_name=_("Notes"), blank=True, null=True)
    is_active = models.BooleanField(verbose_name=_("Is active?"), default=False)
    reference_date = models.DateField(verbose_name=_("Reference date"), blank=True, null=True)
    gap_filling_method = enum.EnumField(GAP_FILLING_METHOD, verbose_name=_("Gap filling method"), blank=True, null=True)

    # Fields used to check if a new AHHS value is different from the active one.
    # Meta fields like created_at, modified_at, created_by, last_modified_by and is_active are not compared.
    DATA_FIELDS = (
        "size",
        "reference_date",
        "gap_filling_method",
        "data_source_category",
        "source",
        "source_link",
        "notes",
    )

    country_id: int

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["country", "year"],
                condition=Q(is_active=True),
                name="unique_active_household_size_per_country_year",
            ),
        ]

    def __str__(self):
        return f"PK:{self.pk}-Country-ID:{self.country_id}-Year:{self.year}"

    @classmethod
    def calculate_gap_filling_method(cls, year, reference_year):
        if year == reference_year:
            return cls.GAP_FILLING_METHOD.EXACT_YEAR
        if year < reference_year:
            return cls.GAP_FILLING_METHOD.BACKWARD_FILLING
        return cls.GAP_FILLING_METHOD.FORWARD_FILLING

    @staticmethod
    def _normalize_for_comparison(value):
        if value is None:
            return ""
        if isinstance(value, str):
            return value.strip()
        return value

    def has_same_data(self, data):
        for field in self.DATA_FIELDS:
            old_value = self._normalize_for_comparison(getattr(self, field))
            new_value = self._normalize_for_comparison(data.get(field))
            if old_value != new_value:
                return False
        return True

    @classmethod
    @transaction.atomic
    def replace_active(cls, country, year, **fields):
        """
        Archive the active household size of the country and year, and create a new active one.
        We never update a household size directly, so the old values are kept as history.
        This is used by both the household size mutation and the update_ahhs command.
        """
        # Lock the country so that two requests at the same time can't create two active values
        Country.objects.select_for_update().filter(pk=country.pk).first()
        old_active_values = cls.objects.filter(country=country, year=year, is_active=True)
        old_active_values.update(is_active=False)

        fields["country"] = country
        fields["year"] = year
        fields["is_active"] = True
        return cls.objects.create(**fields)

    class CarryOverRefused(Exception):
        pass

    @classmethod
    @transaction.atomic
    def carry_over(cls, *, user: User) -> typing.List["HouseholdSize"]:
        """
        Copy the active values of the latest year that has any (source year) into the year after it (target year).
        A country with no value in the source year gets no value.
        The target year has no active value, because the source year is the latest year with one.
        NOTE: Refuses when the target year is more than one year after the current year, so years are carried
        one at a time.
        gap_filling_method is derived from target_year and reference_date, the same as the update_ahhs command.
        """
        # NOTE: Lock every country so a concurrent carry-over or edit can't add a value between
        # finding the source year and the insert (replace_active takes the same lock)
        list(Country.objects.select_for_update().order_by("pk").values_list("pk", flat=True))
        source_year = cls.objects.filter(is_active=True).aggregate(year=Max("year"))["year"]
        if source_year is None:
            raise cls.CarryOverRefused("There are no household size values to carry over.")
        target_year = source_year + 1
        if target_year > timezone.now().year + 1:
            raise cls.CarryOverRefused(f"Year {target_year} is more than one year after the current year.")

        latest_values = cls.objects.filter(year=source_year, is_active=True)
        carried_values = [
            cls(
                **{field: getattr(value, field) for field in cls.DATA_FIELDS},
                country_id=value.country_id,
                year=target_year,
                is_active=True,
                created_by=user,
                last_modified_by=user,
            )
            for value in latest_values
        ]
        for value in carried_values:
            value.gap_filling_method = (
                cls.calculate_gap_filling_method(target_year, value.reference_date.year) if value.reference_date else None
            )
        return cls.objects.bulk_create(carried_values)

    @classmethod
    def get_excel_sheets_data(cls, user_id, filters):
        from apps.country.filters import HouseholdSizeFilter

        class DummyRequest:
            def __init__(self, user):
                self.user = user

        qs = HouseholdSizeFilter(
            data=filters,
            request=DummyRequest(user=User.objects.get(id=user_id)),
        ).qs

        headers = OrderedDict(
            country__iso3="ISO3",
            country__region__name="Region Name",
            country__idmc_short_name="Country",
            year="Year",
            size="AHHS",
            # NOTE: reference year is the year since when the data is being referred.
            # entry created year is confusingly used to represnt this.
            # https://github.com/toggle-corp/togglecorp-meta/issues/1526#issuecomment-4197659091
            data_source_category="Data Source Category",
            source="Source",
            source_link="Source Link",
            notes="Notes",
            reference_date="Reference date",
            gap_filling_method="Gap filling method",
        )
        values = qs.order_by("year").values(*headers.keys())

        def transformer(datum):
            gap_filling_method = HouseholdSize.GAP_FILLING_METHOD.get(datum.get("gap_filling_method"))

            return {
                **datum,
                "gap_filling_method": getattr(gap_filling_method, "label", None),
            }

        return {
            "headers": headers,
            "data": values,
            "formulae": None,
            "transformer": transformer,
        }
