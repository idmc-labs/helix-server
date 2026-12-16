from rest_framework import serializers as drf_serializers

from apps.contrib.commons import DATE_ACCURACY
from apps.contrib.management.base import BaseImportCommand
from apps.contrib.management.base.lookups import EnumLookup
from apps.crisis.models import Crisis
from apps.event.models import Event
from apps.event.serializers import EventUpdateSerializer


def _is_excluded_field(field) -> bool:
    """
    True for fields we keep out of the template:
    - nested / many-to-many (a single typeable cell cannot hold them)
    - foreign keys (``RelatedField``), which would need a raw related id per cell
    """
    return isinstance(
        field,
        (
            drf_serializers.RelatedField,
            drf_serializers.ManyRelatedField,
            drf_serializers.ListSerializer,
            drf_serializers.ListField,
            drf_serializers.BaseSerializer,
        ),
    )


class Command(BaseImportCommand):
    help = (
        "Bulk update event fields (including hazard intensity and footprint) from an .xlsx sheet. "
        "Use --make-template to generate a blank template."
    )

    model = Event
    update_serializer = EventUpdateSerializer
    update_only = True
    match_columns = (("event_id", "pk"),)

    #: Enum columns resolve by member name (e.g. ``DISASTER``, ``DAY``) instead of the raw integer
    #: the serializer's ChoiceField would otherwise require, and list their choices in the template.
    lookups = [
        EnumLookup("event_type", Crisis.CRISIS_TYPE),
        EnumLookup("start_date_accuracy", DATE_ACCURACY),
        EnumLookup("end_date_accuracy", DATE_ACCURACY),
    ]

    #: ``id`` is matched on through the ``event_id`` column, so it is never imported directly.
    #: (The derived ``disaster_sub_category`` is a foreign key, already dropped by ``_is_excluded_field``.)
    EXTRA_EXCLUDED_FIELDS = frozenset({"id"})

    def import_columns(self):
        """Match key + every writable serializer field, skipping nested, m2m and foreign-key columns."""
        excluded = {name for name, field in EventUpdateSerializer().fields.items() if _is_excluded_field(field)}
        return [column for column in super().import_columns() if column not in excluded]

    def column_types(self):
        types = super().column_types()
        types["event_id"] = "number"
        return types
