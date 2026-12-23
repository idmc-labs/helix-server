from django.contrib import admin

from apps.gidd.models import (
    GiddRelease,GiddReleaseRevision
    
)
admin.site.register(GiddRelease)
admin.site.register(GiddReleaseRevision)
