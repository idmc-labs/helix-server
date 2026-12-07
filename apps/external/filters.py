import django_filters
from django import forms
from django.core.exceptions import ImproperlyConfigured
from django.core.exceptions import ValidationError as DjangoValidationError
from django_filters.filterset import FilterSetMetaclass
from django_filters.rest_framework import FilterSet
from rest_framework.exceptions import ValidationError

from apps.gidd.views import GiddOrderingFilter

LOOKUP_SEPARATOR = "__"


class MultiValueFilter(django_filters.BaseInFilter, django_filters.CharFilter):
    """Several comma-separated values, matched with `__in`: `?hazard_type=FLOOD,STORM`."""

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("help_text", "One or more values, separated by commas.")
        super().__init__(*args, **kwargs)

    def clean_values(self, values):
        return [value.strip() for value in values or [] if value and value.strip()]

    def filter(self, qs, value):
        values = self.clean_values(value)
        try:
            return super().filter(qs, values)
        except (ValueError, DjangoValidationError):
            # A value the column cannot hold, like a word against an id: the ORM raises while
            # building the lookup, which would otherwise surface as a 500.
            raise ValidationError({self.param_name: [f"Invalid value in: {', '.join(values)}."]})

    @property
    def param_name(self):
        # A Filter does not store the name it is declared under; its FilterSet does.
        filters = getattr(getattr(self, "parent", None), "filters", {})
        return next((name for name, declared in filters.items() if declared is self), self.field_name)


class Iso3Filter(MultiValueFilter):
    """One or more ISO3 codes in any letter case: `?iso3=npl,IND`.

    Replaces both `iso3__iexact` and `iso3__in`. Codes are stored upper case, so the input is
    upper-cased and matched with a plain `__in`, which keeps an index on the column usable.
    """

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("field_name", "iso3")
        kwargs.setdefault("help_text", "One or more ISO3, separated by commas, in any letter case.")
        super().__init__(*args, **kwargs)

    def clean_values(self, values):
        return [value.upper() for value in super().clean_values(values)]


def resolve_keys(keys) -> dict:
    """Key -> stored value, from an enum class, a dict, or a callable returning either.

    A callable is read on each request, for key sets kept in the database (classifications).
    """
    if callable(keys) and not isinstance(keys, type):
        keys = keys()
    if isinstance(keys, dict):
        return dict(keys)
    return {member.name: member.value for member in keys}


class KeyField(forms.CharField):
    """Cleans fixed keys in any letter case to their canonical spelling, refusing any other."""

    def __init__(self, *, keys, multiple=False, **kwargs):
        self.keys = keys
        self.multiple = multiple
        super().__init__(**kwargs)

    def clean(self, value):
        value = super().clean(value)
        tokens = [token.strip() for token in (value or "").split(",") if token.strip()] if self.multiple else [value]
        tokens = [token for token in tokens if token]
        if not tokens:
            return [] if self.multiple else None
        canonical = {key.upper(): key for key in resolve_keys(self.keys)}
        unknown = [token for token in tokens if token.upper() not in canonical]
        if unknown:
            accepted = ", ".join(sorted(canonical.values()))
            raise forms.ValidationError(
                [f"Invalid value '{token}'. Accepted values: {accepted}." for token in unknown], code="invalid_choice"
            )
        cleaned = [canonical[token.upper()] for token in tokens]
        return cleaned if self.multiple else cleaned[0]


class KeyFilter(django_filters.Filter):
    """A fixed value sent as its stable key, accepted in any letter case: `?cause=conflict`.

    `keys` is an enum class, a dict of key -> stored value, or a callable returning either. The
    filter matches the stored value; a `method` receives the canonical key (or list of keys) instead.
    `multiple=True` takes comma-separated keys, matched with `__in`.

        cause = KeyFilter(keys=CRISIS_TYPE_PUBLIC)
        cause_key = KeyFilter(keys=CRISIS_TYPE_PUBLIC, method="filter_cause_key")  # method gets "CONFLICT"
    """

    field_class = KeyField

    def __init__(self, *args, keys, multiple=False, **kwargs):
        if not callable(keys) or isinstance(keys, type):
            kwargs.setdefault(
                "help_text",
                f"{'One or more of' if multiple else 'One of'}: {', '.join(resolve_keys(keys))}, in any letter case."
                + (" Separate several with commas." if multiple else ""),
            )
        super().__init__(*args, keys=keys, multiple=multiple, **kwargs)
        self.keys = keys
        self.multiple = multiple
        if multiple:
            self.lookup_expr = "in"

    def filter(self, qs, value):
        if value in (None, "", []):
            return qs
        mapping = resolve_keys(self.keys)
        value = [mapping[key] for key in value] if self.multiple else mapping[value]
        return super().filter(qs, value)


class ContainsFilter(django_filters.CharFilter):
    """Matches part of the value, ignoring case: the v2 form of a v1 `<field>__icontains`."""

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("lookup_expr", "icontains")
        kwargs.setdefault("help_text", "Matches any part of the value, in any letter case.")
        super().__init__(*args, **kwargs)


class StrictFilterSetMetaclass(FilterSetMetaclass):
    def __new__(mcs, name, bases, attrs):
        new_class = super().__new__(mcs, name, bases, attrs)
        suffixed = sorted(
            filter_name for filter_name in getattr(new_class, "base_filters", {}) if LOOKUP_SEPARATOR in filter_name
        )
        if suffixed:
            raise ImproperlyConfigured(
                f"{name} declares parameters with a lookup suffix: {', '.join(suffixed)}. "
                "Name each parameter after its field and set the lookup on the filter."
            )
        return new_class


class StrictFilterSet(FilterSet, metaclass=StrictFilterSetMetaclass):
    """A FilterSet whose parameters are named after their field, never `<field>__<lookup>`.

    Declare each filter explicitly rather than through `Meta.fields`, whose dict form names every
    parameter after its lookup. A parameter name containing `__` fails at class creation, so a
    suffixed name cannot reach the API.

        class DisasterFilterSet(StrictFilterSet):
            iso3 = Iso3Filter()
            event_name = ContainsFilter(field_name="event_name")
            hazard_type = MultiValueFilter(field_name="hazard_type")
    """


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
