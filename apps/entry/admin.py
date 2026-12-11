from django.contrib import admin

from apps.entry.models import (
    Entry,
    Figure,
    FigureLocation,
    FigureTag,
)
from apps.hawk.admin import (
    HAWK_ADMIN_LIST_DISPLAY,
    HAWK_ADMIN_LIST_FILTER,
    HAWK_ADMIN_READONLY_FIELDS,
)


@admin.register(FigureLocation)
class FigureLocationAdmin(admin.ModelAdmin):
    list_display = ("id", "display_name", "country_code", "pcode", *HAWK_ADMIN_LIST_DISPLAY)
    list_filter = HAWK_ADMIN_LIST_FILTER
    readonly_fields = HAWK_ADMIN_READONLY_FIELDS


admin.site.register(FigureTag)
admin.site.register(Figure)
admin.site.register(Entry)
