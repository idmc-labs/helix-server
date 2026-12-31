from admin_auto_filters.filters import AutocompleteFilterFactory
from django.contrib import admin

from apps.country.models import (
    ContextualAnalysis,
    Country,
    CountryRegion,
    GeographicalGroup,
    HouseholdSize,
    SaddPopulation,
    Summary,
)


@admin.register(HouseholdSize)
class HouseholdSizeAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "country",
        "year",
        "size",
    )
    list_filter = (
        AutocompleteFilterFactory("Country", "country"),
        "year",
    )

    def get_queryset(self, request):
        return super().get_queryset(request).select_related("country")


@admin.register(SaddPopulation)
class SaddPopulationAdmin(admin.ModelAdmin):
    list_display = ("id", "country", "year", "sex", "is_active", "created_at", "created_by")
    list_filter = (
        AutocompleteFilterFactory("Country", "country"),
        "year",
        "sex",
        "is_active",
    )

    def get_queryset(self, request):
        return super().get_queryset(request).select_related("country", "created_by", "last_modified_by")

    # Only an upload changes the values, because it keeps the replaced rows.
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


admin.site.register(GeographicalGroup)
admin.site.register(CountryRegion)
admin.site.register(ContextualAnalysis)
admin.site.register(Summary)
admin.site.register(Country)
