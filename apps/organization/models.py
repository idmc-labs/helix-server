from collections import OrderedDict

from django.contrib.auth import get_user_model
from django.contrib.postgres.aggregates.general import StringAgg
from django.db import models
from django.utils.translation import gettext_lazy as _
from django_enumfield import enum

from apps.common.utils import EXTERNAL_ARRAY_SEPARATOR
from apps.contrib.models import MetaInformationArchiveAbstractModel, SoftDeleteModel

User = get_user_model()


class SourceType(MetaInformationArchiveAbstractModel, models.Model):
    """IDMC source type. Its level is the Source Type Classification of every organization of this type."""

    ORDERING_ALLOWLIST = frozenset(
        {
            "id",
            "level",
            "name",
        }
    )

    class SOURCE_TYPE_CLASSIFICATION(enum.Enum):
        LEVEL_1 = 1
        LEVEL_2 = 2
        LEVEL_3 = 3

        __labels__ = {
            LEVEL_1: _("Level 1"),
            LEVEL_2: _("Level 2"),
            LEVEL_3: _("Level 3"),
        }

    name = models.CharField(verbose_name=_("Name"), max_length=256)
    level = enum.EnumField(SOURCE_TYPE_CLASSIFICATION, verbose_name=_("Source type classification"))

    class Meta:
        ordering = ["level", "name"]

    def __str__(self):
        return self.name


class SourceSubType(MetaInformationArchiveAbstractModel, models.Model):
    """IDMC source subtype. Users pick the subtype of an organization; its type follows from it."""

    ORDERING_ALLOWLIST = frozenset(
        {
            "id",
            "name",
            "source_type__level",
            "source_type__name",
        }
    )

    name = models.CharField(verbose_name=_("Name"), max_length=256)
    source_type = models.ForeignKey(
        SourceType,
        verbose_name=_("Source type"),
        on_delete=models.PROTECT,
        related_name="sub_types",
    )
    organization_kind = models.ForeignKey(
        "OrganizationKind",
        verbose_name=_("Organization kind"),
        help_text=_("The deprecated kind given to organizations of this subtype"),
        blank=True,
        null=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )

    class Meta:
        ordering = ["source_type__level", "source_type__name", "name"]

    def __str__(self):
        return f"{self.source_type} - {self.name}"


# Deprecated: use SourceSubType. The published GIDD figures still read it.
class OrganizationKind(MetaInformationArchiveAbstractModel, models.Model):
    # organizationKindList
    ORDERING_ALLOWLIST = frozenset(
        {
            "created_at",
            "id",
            "modified_at",
            "name",
            "reliability",
        }
    )

    class ORGANIZATION_RELIABILITY(enum.Enum):
        LOW = 0
        MEDIUM = 1
        HIGH = 2

    name = models.CharField(verbose_name=_("Title"), max_length=256)
    reliability = enum.EnumField(
        ORGANIZATION_RELIABILITY, verbose_name=_("Reliability"), default=ORGANIZATION_RELIABILITY.LOW
    )

    class Meta:
        indexes = [
            models.Index(fields=["name"]),
            models.Index(fields=["reliability"]),
        ]

    def __str__(self):
        return self.name


class Organization(MetaInformationArchiveAbstractModel, SoftDeleteModel, models.Model):
    # organizationList
    ORDERING_ALLOWLIST = frozenset(
        {
            "category",
            "countries__idmc_short_name",
            "created_at",
            "id",
            "modified_at",
            "name",
            "organization_kind__name",
            "short_name",
            "source_sub_type__name",
            "source_sub_type__source_type__level",
            "source_sub_type__source_type__name",
        }
    )

    class ORGANIZATION_CATEGORY(enum.Enum):
        UNKNOWN = 0
        REGIONAL = 1
        INTERNATIONAL = 2
        NATIONAL = 3
        LOCAL = 4
        OTHER = 5

        __labels__ = {
            UNKNOWN: _("Unknown"),
            REGIONAL: _("Regional"),
            INTERNATIONAL: _("International"),
            NATIONAL: _("National"),
            LOCAL: _("Local"),
            OTHER: _("Other"),
        }

    name = models.CharField(verbose_name=_("Title"), max_length=512)
    short_name = models.CharField(verbose_name=_("Short Name"), max_length=64, null=True)
    category = enum.EnumField(
        ORGANIZATION_CATEGORY, verbose_name=_("Geographical Coverage"), default=ORGANIZATION_CATEGORY.UNKNOWN
    )
    countries = models.ManyToManyField(
        "country.Country", blank=True, verbose_name=_("Countries"), related_name="organizations"
    )
    source_sub_type = models.ForeignKey(
        SourceSubType,
        verbose_name=_("Organization Type"),
        blank=True,
        null=True,
        on_delete=models.PROTECT,  # A subtype still used by an organization cannot be deleted.
        related_name="organizations",
    )
    # Deprecated: the serializer fills it from source_sub_type when it is empty.
    organization_kind = models.ForeignKey(
        "OrganizationKind",
        verbose_name=_("Organization Type"),
        blank=True,
        null=True,
        on_delete=models.SET_NULL,
        related_name="organizations",
    )
    methodology = models.TextField(verbose_name=_("Methodology"), blank=True, null=True)
    parent = models.ForeignKey(
        "Organization",
        verbose_name=_("Organization"),
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="sub_organizations",
    )

    class Meta:
        indexes = [
            models.Index(fields=["name"]),
            models.Index(fields=["short_name"]),
        ]

    @classmethod
    def get_excel_sheets_data(cls, user_id, filters):
        from apps.organization.filters import OrganizationFilter

        class DummyRequest:
            def __init__(self, user):
                self.user = user

        headers = OrderedDict(
            id="ID",
            created_by__full_name="Created by",
            created_at="Created at",
            last_modified_by__full_name="Updated by",
            modified_at="Updated at",
            name="Name",
            source_sub_type__source_type__name="Organization type",
            source_sub_type__name="Organization subtype",
            # Extra added fields
            countries_iso3="ISO3",
            category="Geographical coverage",
            countries_name="Countries",
            # Extra added fields
            old_id="Old ID",
            short_name="Short name",
            methodology="Methodology",
        )
        data = (
            OrganizationFilter(
                data=filters,
                request=DummyRequest(user=User.objects.get(id=user_id)),
            )
            .qs.annotate(
                countries_iso3=StringAgg("countries__iso3", EXTERNAL_ARRAY_SEPARATOR, distinct=True),
                # sourced_entries_count=models.Count('sourced_entries', distinct=True),
                # published_entries_count=models.Count('published_entries', distinct=True),
                countries_name=StringAgg("countries__idmc_short_name", EXTERNAL_ARRAY_SEPARATOR, distinct=True),
            )
            .order_by("created_at")
        )

        def transformer(datum):
            return {
                **datum,
                **dict(
                    category=getattr(Organization.ORGANIZATION_CATEGORY.get(datum["category"]), "label", ""),
                ),
            }

        return {
            "headers": headers,
            "data": data.values(*[header for header in headers.keys()]),
            "formulae": None,
            "transformer": transformer,
        }

    def __str__(self):
        return self.name
