from django.contrib import admin

from apps.organization.models import Organization, OrganizationKind, SourceSubType, SourceType

admin.site.register(Organization)
admin.site.register(OrganizationKind)
admin.site.register(SourceType)
admin.site.register(SourceSubType)
