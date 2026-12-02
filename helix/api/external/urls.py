from django.urls import include, path

from helix.openapi import (
    CustomRedocView,
    CustomSwaggerView,
    V1SchemaView,
    V2SchemaView,
)

urlpatterns = [
    # v2 endpoints
    path("v2/", include("helix.api.external.v2.urls")),
    # OpenAPI: one schema per version, each scoped to its own urlconf
    path("api-schema/", V1SchemaView.as_view(), name="schema"),
    path("api-schema/v2/", V2SchemaView.as_view(), name="schema-v2"),
    # Docs
    path("", CustomSwaggerView.as_view(), name="swagger-ui"),
    path("docs/redoc/", CustomRedocView.as_view(), name="redoc"),
    path("docs/redoc/v2/", CustomRedocView.as_view(default_version="v2"), name="redoc-v2"),
    # v1 endpoints
    path("", include("helix.api.external.v1.urls")),
]
