from django.core.exceptions import ImproperlyConfigured
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import BasePermission

from utils.common import track_gidd

CLIENT_ID_QUERY_PARAM = "client_id"


class RegisteredClientPermission(BasePermission):
    """Admit only a registered, active client, and count the request against it.

    Reuses `track_gidd`, the check v1 runs: the client must be in the registry and active, and each
    admitted request is counted per client and endpoint type, which is what per-client usage
    reporting reads. Run as a permission, so it applies before the view builds a queryset
    and to every action, rather than depending on each `get_queryset` remembering to call it.

    The view names the endpoint type it is counted under in `client_api_type`, an
    `ExternalApiDump.ExternalApiType` value. The admitted client is kept on `request.client`.
    """

    def has_permission(self, request, view):
        api_type = getattr(view, "client_api_type", None)
        if api_type is None:
            raise ImproperlyConfigured(
                f"{type(view).__name__} uses RegisteredClientPermission but does not define `client_api_type`."
            )
        client_id = request.query_params.get(CLIENT_ID_QUERY_PARAM)
        if not client_id:
            raise PermissionDenied(f"`{CLIENT_ID_QUERY_PARAM}` is required: send the identifier of your registered client.")
        request.client = track_gidd(client_id, api_type, viewset=view)
        return True
