"""One error shape for the external API: `{"errors": [{"parameter": "...", "message": "..."}]}`.

A client parses one format whatever went wrong. `parameter` names the query parameter the error is
about, and is empty when the error is not about one (not found, not permitted, server error).

The handler is opted into per view through `ErrorShapeMixin` rather than set globally in
`REST_FRAMEWORK`, so v1 keeps answering in DRF's default shape.
"""

import logging

from rest_framework import status
from rest_framework.exceptions import APIException, ValidationError
from rest_framework.response import Response
from rest_framework.settings import api_settings
from rest_framework.views import exception_handler as drf_exception_handler

logger = logging.getLogger(__name__)

# The statuses anything else DRF produces is folded into the nearest one.
ALLOWED_STATUSES = {
    status.HTTP_400_BAD_REQUEST,
    status.HTTP_403_FORBIDDEN,
    status.HTTP_404_NOT_FOUND,
    status.HTTP_500_INTERNAL_SERVER_ERROR,
    status.HTTP_503_SERVICE_UNAVAILABLE,
}

SERVER_ERROR_MESSAGE = "A server error occurred."


class ServiceUnavailable(APIException):
    """503 with a `Retry-After` header, for a resource that is being prepared."""

    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    default_detail = "This resource is being prepared. Try again later."
    default_code = "service_unavailable"

    def __init__(self, retry_after: int, detail=None, code=None):
        super().__init__(detail, code)
        self.retry_after = retry_after


def normalize_status(code: int) -> int:
    if code in ALLOWED_STATUSES:
        return code
    if code == status.HTTP_401_UNAUTHORIZED:
        return status.HTTP_403_FORBIDDEN
    if code < 500:
        return status.HTTP_400_BAD_REQUEST
    return status.HTTP_500_INTERNAL_SERVER_ERROR


def flatten_errors(detail, parameter: str = ""):
    """DRF error detail -> a flat list of `{parameter, message}`.

    A dict maps parameter names to their messages; a nested dict is joined with dots. DRF's
    non-field key is not a parameter, so its messages carry an empty one.
    """
    if isinstance(detail, dict):
        errors = []
        for key, value in detail.items():
            key = "" if key == api_settings.NON_FIELD_ERRORS_KEY else str(key)
            nested = ".".join(part for part in (parameter, key) if part)
            errors.extend(flatten_errors(value, nested))
        return errors
    if isinstance(detail, (list, tuple)):
        return [error for item in detail for error in flatten_errors(item, parameter)]
    return [{"parameter": parameter, "message": str(detail)}]


def exception_handler(exc, context):
    response = drf_exception_handler(exc, context)

    if response is None:
        # Not an API exception: DRF would let it propagate to Django's HTML 500 page. Log it so the
        # traceback still reaches Sentry, and answer in the shape without leaking detail.
        logger.exception("Unhandled exception in external API view", exc_info=exc)
        return Response(
            {"errors": [{"parameter": "", "message": SERVER_ERROR_MESSAGE}]},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )

    if isinstance(exc, ValidationError):
        errors = flatten_errors(response.data)
    else:
        # Not about one parameter, even when an exception carries a dict detail.
        errors = [{"parameter": "", "message": error["message"]} for error in flatten_errors(response.data)]
    response.data = {"errors": errors}

    response.status_code = normalize_status(response.status_code)
    if response.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR:
        response.data = {"errors": [{"parameter": "", "message": SERVER_ERROR_MESSAGE}]}

    # `WWW-Authenticate` belongs to a 401, which this contract answers as 403.
    if "WWW-Authenticate" in response:
        del response["WWW-Authenticate"]
    if isinstance(exc, ServiceUnavailable):
        response["Retry-After"] = str(exc.retry_after)
    return response


class ErrorShapeMixin:
    """Answer every error raised by the view in the external API's error shape."""

    def get_exception_handler(self):
        return exception_handler
