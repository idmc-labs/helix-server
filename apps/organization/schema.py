import graphene
from graphene_django_extras import DjangoObjectField

from apps.contact.schema import ContactListType
from apps.country.schema import CountryType
from apps.organization.enums import OrganizationCategoryTypeGrapheneEnum, OrganizationReliablityEnum, SourceTypeLevelEnum
from apps.organization.filters import OrganizationFilter, OrganizationKindFilter, SourceSubTypeFilter, SourceTypeFilter
from apps.organization.models import Organization, OrganizationKind, SourceSubType, SourceType
from utils.graphene.enums import EnumDescription
from utils.graphene.fields import DjangoPaginatedListObjectField
from utils.graphene.pagination import PageGraphqlPaginationWithoutCount
from utils.graphene.relation_loaders import RelationBatchedDjangoObjectType
from utils.graphene.types import CustomDjangoListObjectType


class OrganizationType(RelationBatchedDjangoObjectType):
    class Meta:
        model = Organization
        # sourced_figures and published_entries are unbounded fan-out (one organization sources
        # 15,312 figures and publishes 3,321 entries); read them via
        # figureList(filters: {filterFigureSources: [id]}) and
        # entryList(filters: {filterEntryPublishers: [id]}). Both are strict membership tests over
        # the M2M through table and reproduce the removed sets exactly.
        # sourced_report, published_report, sourced_extractionquery and published_extractionquery
        # are this organization's appearances in the stored figure filter of a report or a saved
        # extraction query; reportList and extractionQueryList cannot filter on that selection, so
        # those four have no bounded replacement.
        # sub_organizations is the reverse of Organization.parent and OrganizationFilter has no
        # parent filter, so it has no bounded replacement either.
        exclude_fields = (
            "sourced_figures",
            "published_entries",
            "sourced_report",
            "published_report",
            "sourced_extractionquery",
            "published_extractionquery",
            "sub_organizations",
        )

    category = graphene.Field(OrganizationCategoryTypeGrapheneEnum)
    category_display = EnumDescription(source="get_category_display")
    contacts = DjangoPaginatedListObjectField(
        ContactListType, pagination=PageGraphqlPaginationWithoutCount(page_size_query_param="pageSize")
    )
    source_sub_type = graphene.Field("apps.organization.schema.SourceSubTypeObjectType")
    organization_kind = graphene.Field(
        "apps.organization.schema.OrganizationKindObjectType", deprecation_reason="Use sourceSubType."
    )
    countries = graphene.List(graphene.NonNull(CountryType), required=True)

    # source_sub_type, organization_kind (forward FKs) + countries (M2M) are auto-wired via
    # RelationBatchedDjangoObjectType -> RelationNodeLoader / M2MListLoader.


class OrganizationListType(CustomDjangoListObjectType):
    class Meta:
        filterset_class = OrganizationFilter
        model = Organization


class SourceTypeObjectType(RelationBatchedDjangoObjectType):
    class Meta:
        model = SourceType
        exclude_fields = ("sub_types",)

    level = graphene.Field(SourceTypeLevelEnum, required=True)
    level_display = EnumDescription(source="get_level_display")


class SourceTypeListType(CustomDjangoListObjectType):
    class Meta:
        model = SourceType
        filterset_class = SourceTypeFilter


class SourceSubTypeObjectType(RelationBatchedDjangoObjectType):
    class Meta:
        model = SourceSubType
        exclude_fields = ("organizations", "organization_kind")

    source_type = graphene.Field(SourceTypeObjectType, required=True)


class SourceSubTypeListType(CustomDjangoListObjectType):
    class Meta:
        model = SourceSubType
        filterset_class = SourceSubTypeFilter


class OrganizationKindObjectType(RelationBatchedDjangoObjectType):
    class Meta:
        model = OrganizationKind

    organizations = DjangoPaginatedListObjectField(
        OrganizationListType, pagination=PageGraphqlPaginationWithoutCount(page_size_query_param="pageSize")
    )
    reliability = graphene.Field(OrganizationReliablityEnum)
    reliability_display = EnumDescription(source="get_reliability_display_display")


class OrganizationKindListType(CustomDjangoListObjectType):
    class Meta:
        model = OrganizationKind
        filterset_class = OrganizationKindFilter


class Query:
    organization = DjangoObjectField(OrganizationType)
    organization_list = DjangoPaginatedListObjectField(
        OrganizationListType, pagination=PageGraphqlPaginationWithoutCount(page_size_query_param="pageSize")
    )
    source_type_list = DjangoPaginatedListObjectField(
        SourceTypeListType, pagination=PageGraphqlPaginationWithoutCount(page_size_query_param="pageSize")
    )
    source_sub_type_list = DjangoPaginatedListObjectField(
        SourceSubTypeListType, pagination=PageGraphqlPaginationWithoutCount(page_size_query_param="pageSize")
    )
    organization_kind = DjangoObjectField(OrganizationKindObjectType)
    organization_kind_list = DjangoPaginatedListObjectField(
        OrganizationKindListType, pagination=PageGraphqlPaginationWithoutCount(page_size_query_param="pageSize")
    )
