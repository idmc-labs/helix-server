from apps.contrib.commons import DATE_ACCURACY
from apps.contrib.management.base import BaseImportCommand, EnumLookup, FKByName
from apps.crisis.models import Crisis
from apps.event.models import DisasterSubType, Event, OtherSubType, ViolenceSubType
from apps.event.serializers import EventUpdateSerializer


class Command(BaseImportCommand):
    help = (
        "Bulk update existing events (including hazard intensity and footprint) from an .xlsx sheet. "
        "Use --make-template to generate a blank template."
    )

    model = Event
    update_serializer = EventUpdateSerializer
    update_only = True

    # Nested and multi-value relations are edited in Helix, not from a sheet.
    EXTRA_EXCLUDED_FIELDS = frozenset(
        {
            "event_codes",
            "countries",
            "context_of_violence",
            "crisis",
            "actor",
            "osv_sub_type",
            "disaster_sub_category",
        }
    )

    # A row fills the sub type that matches its cause; the serializer clears the other two.
    lookups = [
        EnumLookup("event_type", Crisis.CRISIS_TYPE),
        EnumLookup("start_date_accuracy", DATE_ACCURACY),
        EnumLookup("end_date_accuracy", DATE_ACCURACY),
        FKByName("violence_sub_type", ViolenceSubType),
        FKByName("disaster_sub_type", DisasterSubType),
        FKByName("other_sub_type", OtherSubType),
    ]
