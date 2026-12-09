from django_filters.rest_framework import DjangoFilterBackend
from drf_spectacular.openapi import AutoSchema
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter
from rest_framework import mixins, viewsets
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.permissions import AllowAny
from rest_framework.views import APIView

from apps.external.compression import GZipMixin
from apps.external.exceptions import ErrorShapeMixin
from apps.external.filters import SortFilter
from apps.external.paginations import StrictLimitOffsetPagination
from apps.external.permissions import CLIENT_ID_QUERY_PARAM, RegisteredClientPermission

# Taken by every external endpoint: the registered client identifier.
COMMON_QUERY_PARAMS = frozenset({CLIENT_ID_QUERY_PARAM})
FORMAT_QUERY_PARAM = "format"
# The action an export is routed under, at `<list>/export/` (`apps.external.exports.ExportMixin`).
EXPORT_ACTION = "export"


class StrictQueryParamsMixin:
    """Refuse a query parameter the endpoint does not recognize, naming it.

    - the filterset's filters (`filterset_class`)
    - `sort`, when `SortFilter` is a filter backend
    - the paginator's `limit` and `offset`
    - `client_id`
    - `extra_query_params`, for anything else the view reads itself (an export's `format`)

    `format` is refused like any other unknown name unless the view lists it, since only exports
    take it. The check runs before DRF's content negotiation, which would otherwise read `?format=`
    as a renderer choice and answer 404 for a name it does not know.
    """

    extra_query_params = ()

    def get_allowed_query_params(self) -> set:
        allowed = set(COMMON_QUERY_PARAMS) | set(self.extra_query_params)
        for backend in getattr(self, "filter_backends", ()):
            if isinstance(backend, type) and issubclass(backend, SortFilter):
                allowed.add(backend.ordering_param)
        filterset_class = getattr(self, "filterset_class", None)
        if filterset_class is not None:
            allowed.update(filterset_class.base_filters)
        paginator = getattr(self, "paginator", None)
        if paginator is not None:
            allowed.update(
                name
                for name in (getattr(paginator, "limit_query_param", None), getattr(paginator, "offset_query_param", None))
                if name
            )
        return allowed

    def check_query_params(self, request):
        allowed = self.get_allowed_query_params()
        unknown = [name for name in request.query_params if name not in allowed]
        if unknown:
            raise ValidationError({name: [self.unknown_query_param_message(name)] for name in unknown})

    @staticmethod
    def unknown_query_param_message(name):
        if name == FORMAT_QUERY_PARAM:
            return "Not accepted here: only export endpoints take `format`."
        return "Unknown parameter."

    def initial(self, request, *args, **kwargs):
        self.check_query_params(request)
        getattr(super(), "initial")(request, *args, **kwargs)


class ExternalAutoSchema(AutoSchema):
    """Documents `client_id` on every operation, since every external endpoint requires it, the
    page metadata the view adds to each page, and an export's filters and `format`."""

    def is_export(self) -> bool:
        return getattr(self.view, "action", None) == EXPORT_ACTION and hasattr(self.view, "get_export_formats")

    def get_filter_backends(self):
        # An export is not a list to drf-spectacular, which would leave its filters undocumented.
        # It takes the filters but no sort.
        if self.is_export():
            return [
                backend
                for backend in getattr(self.view, "filter_backends", [])
                if not (isinstance(backend, type) and issubclass(backend, SortFilter))
            ]
        return super().get_filter_backends()

    def _get_paginator(self):
        # drf-spectacular builds a fresh paginator for each use, without the view; hand it the view
        # so the page schema can read the view's `page_metadata_schema`.
        paginator = super()._get_paginator()
        if paginator is not None:
            paginator.view = self.view
        return paginator

    def get_export_parameters(self):
        if not self.is_export():
            return []
        formats = list(self.view.get_export_formats())
        default = self.view.default_export_format.key
        return [
            OpenApiParameter(
                FORMAT_QUERY_PARAM,
                OpenApiTypes.STR,
                location=OpenApiParameter.QUERY,
                enum=formats,
                default=default,
                description=f"The file format of the export. Absent, `{default}`.",
            )
        ]

    def get_override_parameters(self):
        return [
            *super().get_override_parameters(),
            *self.get_export_parameters(),
            OpenApiParameter(
                CLIENT_ID_QUERY_PARAM,
                OpenApiTypes.STR,
                location=OpenApiParameter.QUERY,
                required=True,
                description="The identifier of your registered client.",
            ),
        ]


class ExternalGenericViewSet(ErrorShapeMixin, StrictQueryParamsMixin, GZipMixin, viewsets.GenericViewSet):
    """The base of every external API v2 endpoint: the shared conventions, configured once.

    - errors in one shape (`ErrorShapeMixin`)
    - unknown query parameters refused (`StrictQueryParamsMixin`)
    - gzip for a client that accepts it (`GZipMixin`)
    - a registered client required and counted (`RegisteredClientPermission`); the endpoint sets
      `client_api_type`, the type its requests are counted under
    - strict limit/offset paging, with the endpoint's page metadata (`get_page_metadata`)
    - field filters from the endpoint's `filterset_class` (a `StrictFilterSet`), and sorting
      through `sort` over the endpoint's `sort_fields`
    - `client_id` documented on every operation

    No session or token authentication: the API is public, and the client identifier is the only
    credential. An endpoint that does not sort replaces `filter_backends`.
    """

    authentication_classes = []
    permission_classes = [RegisteredClientPermission]
    pagination_class = StrictLimitOffsetPagination
    filter_backends = [DjangoFilterBackend, SortFilter]
    schema = ExternalAutoSchema()
    client_api_type = None


class ExternalListViewSet(mixins.ListModelMixin, ExternalGenericViewSet):
    """A v2 list endpoint."""


class ExternalNotFoundView(ErrorShapeMixin, APIView):
    """Answers any path under the v2 prefix that no endpoint matches, as a 404 in the error shape.

    Routed last in the v2 urlconf. Without it, an unmatched path would get Django's HTML 404 page.
    """

    authentication_classes = []
    permission_classes = [AllowAny]
    schema = None  # not an endpoint; kept out of the documentation

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        raise NotFound("No endpoint matches this path.")
