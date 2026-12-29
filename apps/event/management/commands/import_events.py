from apps.contrib.commons import DATE_ACCURACY
from apps.contrib.management.base import BaseImportCommand, EnumLookup, FKByName, M2MByName
from apps.country.models import Country
from apps.crisis.models import Crisis
from apps.event.models import (
    ContextOfViolence,
    DisasterSubType,
    Event,
    OsvSubType,
    OtherSubType,
    ViolenceSubType,
)
from apps.event.serializers import EventUpdateSerializer


class Command(BaseImportCommand):
    help = (
        "Bulk update existing events (including hazard intensity and footprint) from an .xlsx sheet. "
        "Use --make-template to generate a blank template."
    )

    model = Event
    update_serializer = EventUpdateSerializer
    update_only = True

    # Event codes are nested rows, and crisis and actor have no unique name to type in a cell.
    # The disaster category, sub category and type are set from the disaster sub type.
    EXTRA_EXCLUDED_FIELDS = frozenset({"event_codes", "crisis", "actor", "disaster_sub_category"})

    # A row fills the sub type that matches its cause; the serializer clears the other two.
    lookups = [
        EnumLookup("event_type", Crisis.CRISIS_TYPE),
        EnumLookup("start_date_accuracy", DATE_ACCURACY),
        EnumLookup("end_date_accuracy", DATE_ACCURACY),
        FKByName("violence_sub_type", ViolenceSubType),
        FKByName("disaster_sub_type", DisasterSubType),
        FKByName("other_sub_type", OtherSubType),
        FKByName("osv_sub_type", OsvSubType),
        M2MByName("context_of_violence", ContextOfViolence),
        M2MByName("countries", Country, "iso3", list_values=False),
    ]
