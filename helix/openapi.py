"""OpenAPI schema wiring for the external API (versions v1 and v2).

The external API is served in two versions:

* v1 keeps its historical, unversioned paths (``/external-api/...``) -- the
  public contract, unchanged.
* v2 lives under ``/external-api/v2/``.

Each version publishes its own schema. The schema views are scoped with a
per-version urlconf (``helix/api/external/<vN>/schema_urls.py``), so a v1
schema can never include v2 operations and vice versa -- no page merges the
two. The global preprocessing hook below runs for *every* schema view (drf-
spectacular applies ``PREPROCESSING_HOOKS`` in all generators), so it must not
filter by version -- the per-view urlconf already does that. For CLI
generation pass the urlconf explicitly, e.g.
``manage.py spectacular --urlconf helix.api.external.v2.schema_urls --api-version v2``.

The per-version ``info.version`` / ``info.description`` are stamped by the
``postprocessing_version_info`` hook (keyed on the generator's api_version)
instead of via
``SpectacularAPIView.custom_settings``, which patches the global
``SPECTACULAR_SETTINGS`` and is not thread-safe.
"""

from functools import lru_cache
from pathlib import Path

from django.conf import settings
from drf_spectacular.utils import extend_schema
from drf_spectacular.views import (
    SpectacularAPIView,
    SpectacularRedocView,
    SpectacularSwaggerView,
)

# Per-version description documents (also the default for SPECTACULAR_SETTINGS,
# which stays scoped to v1).
DOCS_DIR = Path(settings.BASE_DIR) / "docs" / "external-api"


def preprocessing_filter_spec(endpoints):
    """Keep only external API endpoints (``/external-api/...``).

    Version-agnostic on purpose: this hook also runs for the v2 schema view,
    so excluding v2 paths here would empty the v2 schema.
    """
    filtered = []
    for path, path_regex, method, callback in endpoints:
        # Remove all but DRF API endpoints
        if path.startswith("/external-api/"):
            filtered.append((path, path_regex, method, callback))
    return filtered


SUPPORTED_VERSIONS = ("v1", "v2")
DEFAULT_VERSION = "v1"


@lru_cache(maxsize=None)
def get_version_description(version):
    """Description document for one API version (read once per process)."""
    return (DOCS_DIR / version / "description.md").read_text()


def postprocessing_version_info(result, generator, request, public):
    """Stamp per-version ``info.version`` / ``info.description``.

    build_root_object() renders the version as ``"<SETTINGS.VERSION> (<api_version>)"``
    (e.g. ``"v1 (v2)"``) and always uses the global description, so set both from
    the generator's api_version. Works for the schema views and the CLI
    (``--api-version``) alike.
    """
    version = generator.api_version or DEFAULT_VERSION
    if version not in SUPPORTED_VERSIONS:
        return result
    info = result.setdefault("info", {})
    info["version"] = version
    info["description"] = get_version_description(version)
    return result


class V1SchemaView(SpectacularAPIView):
    """v1 schema, scoped to the v1 urlconf."""

    urlconf = "helix.api.external.v1.schema_urls"
    api_version = "v1"


class V2SchemaView(SpectacularAPIView):
    """v2 schema, scoped to the v2 urlconf."""

    urlconf = "helix.api.external.v2.schema_urls"
    api_version = "v2"


class VersionSelectMixin:
    """Points a docs view at one version's schema.

    ``?version=vN`` picks the version; otherwise ``default_version`` (set via
    ``as_view(default_version=...)``). Unknown versions fall back to v1.
    """

    schema_url_names = {
        "v1": "schema",
        "v2": "schema-v2",
    }
    default_version = DEFAULT_VERSION

    @extend_schema(exclude=True)
    def get(self, request, *args, **kwargs):
        version = request.GET.get("version") or self.default_version
        if version not in self.schema_url_names:
            version = DEFAULT_VERSION
        self.url_name = self.schema_url_names[version]
        return super().get(request, *args, **kwargs)


class CustomSwaggerView(VersionSelectMixin, SpectacularSwaggerView):
    """Swagger UI with a version selector (one version at a time)."""

    template_name = "drf_spectular/custom_swagger_ui.html"


class CustomRedocView(VersionSelectMixin, SpectacularRedocView):
    """Redoc, one version at a time."""
