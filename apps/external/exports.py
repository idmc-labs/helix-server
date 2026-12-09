"""Exports: one address per resource, its file type picked by `?format=`.

An export is a file prepared ahead of the request. It holds every matching row, unpaged, in the
fixed order its spec states, so it takes the endpoint's filters but no `sort`, `limit` or `offset`.
The view does not build the file: the endpoint says what state its file is in, and the mixin turns
that state into the response.
"""

import enum
import logging
import typing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from django.core.exceptions import ImproperlyConfigured
from django.http import HttpResponseRedirect
from django_filters.utils import translate_validation
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.exceptions import APIException, NotAcceptable, ValidationError
from rest_framework.negotiation import DefaultContentNegotiation
from storages.backends.s3boto3 import S3Boto3Storage

from apps.external.exceptions import ServiceUnavailable
from apps.external.views import EXPORT_ACTION, FORMAT_QUERY_PARAM
from helix.storages import TemporaryStorageEnableAuthString, get_external_storage

logger = logging.getLogger(__name__)


GENERATED_AT_HEADER = "X-Generated-At"


@dataclass(frozen=True)
class ExportFormat:
    key: str  # the value of `?format=`
    content_type: str


JSON = ExportFormat("json", "application/json")
XLSX = ExportFormat("xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
GEOJSON = ExportFormat("geojson", "application/geo+json")


class ExportState(enum.Enum):
    READY = "ready"
    PREPARING = "preparing"
    FAILED = "failed"


@dataclass(frozen=True)
class ExportFile:
    """What an endpoint knows about its export file.

    `name` is the storage path of the file to serve: the current file when ready, the earlier file
    (if any) while a new one is prepared. A file that does not exist yet is `PREPARING` with no name.
    """

    state: ExportState
    name: typing.Optional[str] = None
    generated_at: typing.Optional[datetime] = None


class ExportFailed(APIException):
    """Preparing the file failed. The error handler answers it as a 500 with the generic message."""

    status_code = status.HTTP_500_INTERNAL_SERVER_ERROR
    default_detail = "Preparing the export failed."
    default_code = "export_failed"


class ExportContentNegotiation(DefaultContentNegotiation):
    """`format` names the export's file type, not a renderer, and the body of a response from an
    export is only ever an error. Ignore `?format=` and fall back to the first renderer when the
    `Accept` header asks for the file's type rather than JSON."""

    settings = SimpleNamespace(URL_FORMAT_OVERRIDE=None)

    def select_renderer(self, request, renderers, format_suffix=None):
        try:
            return super().select_renderer(request, renderers, format_suffix)
        except NotAcceptable:
            return renderers[0], renderers[0].media_type


class ExportMixin:
    """Adds the `export` action, routed at `<list>/export/`, to a v2 viewset.

    The endpoint sets:

    - `export_formats`: the formats it offers, e.g. `(XLSX, GEOJSON)`
    - `default_export_format`: the one served when `format` is absent
    - `serves_previous_file`: serve the earlier file while a new one is prepared (IDU), instead of
      a 503 (GIDD)
    - `export_retry_after`: seconds a client waits before retrying a 503
    - `get_export_file(export_format, filters)`: the state of the file for the format and the
      validated filter values

    Mix in before `ExternalGenericViewSet`. Lists on the same viewset still refuse `format`.
    """

    export_formats: typing.Tuple[ExportFormat, ...] = ()
    default_export_format: typing.Optional[ExportFormat] = None
    serves_previous_file = False
    export_retry_after = 60
    content_negotiation_class = ExportContentNegotiation

    # Configuration
    def get_export_formats(self) -> typing.Dict[str, ExportFormat]:
        formats = {export_format.key: export_format for export_format in self.export_formats}
        if not formats or self.default_export_format not in self.export_formats:
            raise ImproperlyConfigured(
                f"{type(self).__name__} must set `export_formats` and a `default_export_format` among them."
            )
        return formats

    def get_export_retry_after(self, export_format: ExportFormat) -> int:
        return self.export_retry_after

    def get_export_file(self, export_format: ExportFormat, filters: dict) -> ExportFile:
        raise NotImplementedError(f"{type(self).__name__} must implement `get_export_file`.")

    # Query parameters
    def get_allowed_query_params(self) -> set:
        allowed = super().get_allowed_query_params()
        if self.action != EXPORT_ACTION:
            return allowed
        # The whole dataset, in a fixed order: no paging, no sort.
        return (allowed - self.get_unpaged_query_params()) | {FORMAT_QUERY_PARAM}

    def get_unpaged_query_params(self) -> set:
        names = set()
        for backend in getattr(self, "filter_backends", ()):
            if hasattr(backend, "ordering_param"):
                names.add(backend.ordering_param)
        paginator = getattr(self, "paginator", None)
        for attr in ("limit_query_param", "offset_query_param"):
            if name := getattr(paginator, attr, None):
                names.add(name)
        return names

    def unknown_query_param_message(self, name):
        if self.action == EXPORT_ACTION and name in self.get_unpaged_query_params():
            return "Not accepted here: an export holds every matching row, unpaged, in a fixed order."
        return super().unknown_query_param_message(name)

    def get_export_format(self) -> ExportFormat:
        formats = self.get_export_formats()
        value = self.request.query_params.get(FORMAT_QUERY_PARAM)
        if value is None:
            return self.default_export_format
        export_format = formats.get(value.strip().lower())
        if export_format is None:
            accepted = ", ".join(formats)
            raise ValidationError({FORMAT_QUERY_PARAM: [f"Invalid value '{value}'. Accepted values: {accepted}."]})
        return export_format

    def get_export_filters(self) -> dict:
        """The validated values of the endpoint's filters that the request sets.

        An export does not filter a queryset in the view, so the filters are checked here, raising
        a 400 the way the list does. A multi-value filter's values are normalized as when it filters
        (`?iso3=npl` and `?iso3=NPL` give the same values), so an export keyed on them is shared.
        """
        filterset_class = getattr(self, "filterset_class", None)
        if filterset_class is None:
            return {}
        filterset = filterset_class(self.request.query_params, request=self.request)
        if not filterset.is_valid():
            raise translate_validation(filterset.errors)
        filters = {}
        for name, value in filterset.form.cleaned_data.items():
            if name not in self.request.query_params:
                continue
            clean_values = getattr(filterset.filters[name], "clean_values", None)
            if clean_values is not None:
                value = clean_values(value)
            if value not in (None, "", []):
                filters[name] = value
        return filters

    # Response
    def get_export_storage(self):
        return get_external_storage()

    def export_redirect(self, export_format: ExportFormat, export_file: ExportFile) -> HttpResponseRedirect:
        """302 to a temporary address of the file, as v1 does (`ExternalEndpointBaseCachedViewMixin`)."""
        storage = self.get_export_storage()
        if isinstance(storage, S3Boto3Storage):
            filename = Path(export_file.name).name
            parameters = {
                "ResponseContentDisposition": f'attachment; filename="{filename}"',
                "ResponseContentType": export_format.content_type,
            }
            with TemporaryStorageEnableAuthString(storage):
                url = storage.url(export_file.name, parameters=parameters)
        else:
            url = self.request.build_absolute_uri(storage.url(export_file.name))
        response = HttpResponseRedirect(url)
        if export_file.generated_at is not None:
            response[GENERATED_AT_HEADER] = export_file.generated_at.isoformat()
        return response

    def export_response(self, export_format: ExportFormat, export_file: ExportFile):
        if export_file.state == ExportState.READY and export_file.name:
            return self.export_redirect(export_format, export_file)
        if export_file.state == ExportState.PREPARING:
            if self.serves_previous_file and export_file.name:
                return self.export_redirect(export_format, export_file)
            raise ServiceUnavailable(retry_after=self.get_export_retry_after(export_format))
        if export_file.state == ExportState.FAILED:
            logger.error("Export failed: %s (%s)", type(self).__name__, export_format.key)
            raise ExportFailed()
        raise ImproperlyConfigured(f"{type(self).__name__}.get_export_file returned a ready file without a name.")

    @extend_schema(
        request=None,
        responses={
            302: OpenApiResponse(
                description=(
                    "Redirect to a temporary address of the file. "
                    f"`{GENERATED_AT_HEADER}` gives when the file was generated."
                )
            ),
            400: OpenApiResponse(OpenApiTypes.OBJECT, description="Invalid parameter."),
            403: OpenApiResponse(OpenApiTypes.OBJECT, description="Client not registered or deactivated."),
            500: OpenApiResponse(OpenApiTypes.OBJECT, description="Preparing the file failed."),
            503: OpenApiResponse(
                OpenApiTypes.OBJECT,
                description="The file is being prepared. Retry after the seconds in `Retry-After`.",
            ),
        },
    )
    @action(detail=False, methods=["get"], url_path=EXPORT_ACTION)
    def export(self, request, *args, **kwargs):
        export_format = self.get_export_format()
        filters = self.get_export_filters()
        return self.export_response(export_format, self.get_export_file(export_format, filters))
