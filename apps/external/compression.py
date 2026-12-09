from django.middleware.gzip import GZipMiddleware
from django.utils.decorators import decorator_from_middleware

# Content types whose body is already compressed.
COMPRESSED_CONTENT_TYPES = frozenset(
    {
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "application/zip",
        "application/gzip",
        "application/x-gzip",
    }
)


def is_compressed(response) -> bool:
    content_type = response.get("Content-Type", "").split(";")[0].strip().lower()
    return content_type in COMPRESSED_CONTENT_TYPES or content_type.startswith(("image/", "video/", "audio/"))


class SelectiveGZipMiddleware(GZipMiddleware):
    def process_response(self, request, response):
        if is_compressed(response):
            return response
        return super().process_response(request, response)


gzip_response = decorator_from_middleware(SelectiveGZipMiddleware)


class GZipMixin:
    """Compress the view's responses for a client that accepts gzip. Mix in on a DRF view."""

    @classmethod
    def as_view(cls, *args, **kwargs):
        return gzip_response(super().as_view(*args, **kwargs))
