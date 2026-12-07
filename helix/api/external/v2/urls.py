from django.urls import re_path

from apps.external.views import ExternalNotFoundView

# v2 namespace: reverse v2 routes as "v2:<name>" so they never collide with
# the (unnamespaced) v1 route names.
app_name = "v2"

urlpatterns = [
    # v2 endpoint patterns go here, above the catch-all.
    # Keep last: any unmatched v2 path answers a 404 in the v2 error shape, not Django's HTML page.
    re_path(r"^.*$", ExternalNotFoundView.as_view(), name="not-found"),
]
