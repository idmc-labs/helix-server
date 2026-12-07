from rest_framework.exceptions import ValidationError
from rest_framework.pagination import LimitOffsetPagination

from apps.gidd.paginations import GiddLimitOffsetPagination


class StrictLimitOffsetPagination(GiddLimitOffsetPagination):
    """Limit/offset paging that refuses a bad `limit` or `offset` instead of correcting it."""

    default_limit = 20
    min_limit = 1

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

    def get_paginated_response(self, data):
        # NOTE: Skip the parent's `last_updated`, keep DRF's envelope.
        return LimitOffsetPagination.get_paginated_response(self, data)

    def get_paginated_response_schema(self, schema):
        return LimitOffsetPagination.get_paginated_response_schema(self, schema)

    def get_schema_operation_parameters(self, view):
        parameters = super().get_schema_operation_parameters(view)
        for parameter in parameters:
            if parameter["name"] == self.limit_query_param:
                parameter["schema"].update(minimum=self.min_limit, maximum=self.max_limit, default=self.default_limit)
            elif parameter["name"] == self.offset_query_param:
                parameter["schema"].update(minimum=0, default=0)
        return parameters
