from django.core.exceptions import ImproperlyConfigured
from rest_framework.exceptions import ValidationError
from rest_framework.pagination import LimitOffsetPagination

from apps.gidd.paginations import GiddLimitOffsetPagination


class StrictLimitOffsetPagination(GiddLimitOffsetPagination):
    """Limit/offset paging that refuses a bad `limit` or `offset` instead of correcting it.

    A page can also carry metadata about the data it came from, such as when it was generated. The
    view supplies it: `get_page_metadata()` returns the fields to add to each page, and
    `page_metadata_schema` describes them for the documentation. A view that supplies neither adds
    nothing, so a list read live (countries, classifications) carries no such field.
    """

    default_limit = 20
    min_limit = 1
    view = None
    envelope_keys = frozenset({"count", "next", "previous", "results"})

    def get_limit(self, request):
        raw = request.query_params.get(self.limit_query_param)
        if raw is None:
            return self.default_limit
        return self._parse_int(raw, self.limit_query_param, minimum=self.min_limit, maximum=self.max_limit)

    def get_offset(self, request):
        raw = request.query_params.get(self.offset_query_param)
        if raw is None:
            return 0
        return self._parse_int(raw, self.offset_query_param, minimum=0)

    @staticmethod
    def _parse_int(raw, param, minimum, maximum=None):
        try:
            value = int(raw)
        except (TypeError, ValueError):
            raise ValidationError({param: ["A whole number is required."]})
        if value < minimum or (maximum is not None and value > maximum):
            bound = f"between {minimum} and {maximum}" if maximum is not None else f"at least {minimum}"
            raise ValidationError({param: [f"Must be {bound}."]})
        return value

    def paginate_queryset(self, queryset, request, view=None):
        if view is not None:
            self.view = view
        return super().paginate_queryset(queryset, request, view)

    def get_page_metadata(self) -> dict:
        get_metadata = getattr(self.view, "get_page_metadata", None)
        metadata = dict(get_metadata()) if get_metadata else {}
        clashing = sorted(set(metadata) & self.envelope_keys)
        if clashing:
            raise ImproperlyConfigured(f"Page metadata cannot replace the paging fields: {', '.join(clashing)}.")
        return metadata

    def get_paginated_response(self, data):
        # NOTE: Skip the parent's `last_updated`, keep DRF's envelope.
        response = LimitOffsetPagination.get_paginated_response(self, data)
        response.data = {**self.get_page_metadata(), **response.data}
        return response

    def get_paginated_response_schema(self, schema):
        schema = LimitOffsetPagination.get_paginated_response_schema(self, schema)
        metadata_schema = getattr(self.view, "page_metadata_schema", None) or {}
        if metadata_schema:
            schema["properties"] = {**metadata_schema, **schema["properties"]}
            schema["required"] = sorted({*schema.get("required", []), *metadata_schema})
        return schema

    def get_schema_operation_parameters(self, view):
        parameters = super().get_schema_operation_parameters(view)
        for parameter in parameters:
            if parameter["name"] == self.limit_query_param:
                parameter["schema"].update(minimum=self.min_limit, maximum=self.max_limit, default=self.default_limit)
            elif parameter["name"] == self.offset_query_param:
                parameter["schema"].update(minimum=0, default=0)
        return parameters
