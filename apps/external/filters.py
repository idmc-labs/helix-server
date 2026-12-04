from django.core.exceptions import ImproperlyConfigured
from rest_framework.exceptions import ValidationError

from apps.gidd.views import GiddOrderingFilter


class SortFilter(GiddOrderingFilter):
    """Sorting through `sort`, bounded by the keys the endpoint names, and always total.

    Each view states its sortable keys once, in `sort_fields`: an iterable of keys that are also
    ORM paths, or a dict mapping each public key to the ORM path it sorts on, for a key whose
    response name differs from its column. Nothing is derived from the serializer, so adding a
    response field never makes it sortable by accident.

    Reused from `GiddOrderingFilter`: the tiebreak that makes every sort total (group keys for an
    aggregate, the pk otherwise), the endpoint default ordering surviving `order_by()`, exports left
    unsorted, and `ORDERING_UNSUPPORTED_ACTIONS`.
    """

    ordering_param = "sort"
    ordering_title = "Sort"
    ordering_description = "Comma-separated sort keys; prefix a key with `-` to sort descending."

    def get_sort_fields(self, view) -> dict:
        fields = getattr(view, "sort_fields", None)
        if fields is None:
            raise ImproperlyConfigured(f"{type(view).__name__} uses SortFilter but does not define `sort_fields`.")
        if isinstance(fields, dict):
            return dict(fields)
        return {field: field for field in fields}

    def get_valid_fields(self, queryset, view, context={}):
        return list(self.get_sort_fields(view).items())

    def remove_invalid_fields(self, queryset, fields, view, request):
        mapping = self.get_sort_fields(view)
        valid, unknown = [], []
        for field in fields:
            prefix, key = ("-", field[1:]) if field.startswith("-") else ("", field)
            if key in mapping:
                valid.append(prefix + mapping[key])
            else:
                unknown.append(key)
        if unknown:
            accepted = ", ".join(sorted(mapping))
            raise ValidationError(
                {self.ordering_param: [f"Invalid sort key: '{key}'. Accepted keys: {accepted}." for key in unknown]}
            )
        return valid

    def get_schema_operation_parameters(self, view):
        if getattr(view, "action", None) in getattr(view, "ORDERING_UNSUPPORTED_ACTIONS", ()):
            return []
        keys = sorted(self.get_sort_fields(view))
        return [
            {
                "name": self.ordering_param,
                "required": False,
                "in": "query",
                "description": (
                    f"{self.ordering_description} Accepted keys: {', '.join(keys)}. "
                    "Separate several keys with commas. An unrecognised key is rejected."
                ),
                "schema": {"type": "string"},
            }
        ]
