from django.urls import include, path

urlpatterns = [
    path("external-api/", include("helix.api.external.v1.urls")),
]
