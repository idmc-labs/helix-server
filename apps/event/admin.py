from django.contrib import admin

from apps.contrib.admin import KeyedModelAdmin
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

admin.site.register(Event)
admin.site.register(Violence, KeyedModelAdmin)
admin.site.register(ViolenceSubType, KeyedModelAdmin)
admin.site.register(Actor)
admin.site.register(DisasterType, KeyedModelAdmin)
admin.site.register(DisasterSubType, KeyedModelAdmin)
admin.site.register(DisasterCategory, KeyedModelAdmin)
admin.site.register(DisasterSubCategory, KeyedModelAdmin)
admin.site.register(EventCode)
