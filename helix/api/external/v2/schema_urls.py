from django.urls import include, path

urlpatterns = [
    path("external-api/v2/", include("helix.api.external.v2.urls")),
]
