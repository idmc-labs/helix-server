from django.contrib import admin

from apps.event.models import (
    Actor,
    DisasterCategory,
    DisasterSubCategory,
    DisasterSubType,
    DisasterType,
    Event,
    EventCode,
    Violence,
    ViolenceSubType,
)
from apps.hawk.admin import (
    HAWK_ADMIN_LIST_DISPLAY,
    HAWK_ADMIN_LIST_FILTER,
    HAWK_ADMIN_READONLY_FIELDS,
)


@admin.register(Event)
class EventAdmin(admin.ModelAdmin):
    list_display = ("id", "name", *HAWK_ADMIN_LIST_DISPLAY)
    list_filter = HAWK_ADMIN_LIST_FILTER
    readonly_fields = (*HAWK_ADMIN_READONLY_FIELDS, "event_narrative_hawk")


admin.site.register(Violence)
admin.site.register(ViolenceSubType)
admin.site.register(Actor)
admin.site.register(DisasterType)
admin.site.register(DisasterSubType)
admin.site.register(DisasterCategory)
admin.site.register(DisasterSubCategory)
admin.site.register(EventCode)
