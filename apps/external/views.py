from rest_framework.exceptions import ValidationError

from apps.external.filters import SortFilter

# Taken by every external endpoint: the registered client identifier.
COMMON_QUERY_PARAMS = frozenset({"client_id"})
FORMAT_QUERY_PARAM = "format"


class StrictQueryParamsMixin:
    """Refuse a query parameter the endpoint does not recognize, naming it.

    - the filterset's filters (`filterset_class`)
    - `sort`, when `SortFilter` is a filter backend
    - the paginator's `limit` and `offset`
    - `client_id`
    - `extra_query_params`, for anything else the view reads itself (an export's `format`)

    `format` is refused like any other unknown name unless the view lists it, since only exports
    take it. The check run s before DRF's content negotiation, which would otherwise read `?format=`
    as a renderer choice and answer 404 for a name it does not know.
    """

    extra_query_params = ()

    def get_allowed_query_params(self) -> set:
        allowed = set(COMMON_QUERY_PARAMS) | set(self.extra_query_params)
        for backend in getattr(self, "filter_backends", ()):
            if isinstance(backend, type) and issubclass(backend, SortFilter):
                allowed.add(backend.ordering_param)
        filterset_class = getattr(self, "filterset_class", None)
        if filterset_class is not None:
            allowed.update(filterset_class.base_filters)
        paginator = getattr(self, "paginator", None)
        if paginator is not None:
            allowed.update(
                name
                for name in (getattr(paginator, "limit_query_param", None), getattr(paginator, "offset_query_param", None))
                if name
            )
        return allowed

    def check_query_params(self, request):
        allowed = self.get_allowed_query_params()
        unknown = [name for name in request.query_params if name not in allowed]
        if unknown:
            raise ValidationError({name: [self.unknown_query_param_message(name)] for name in unknown})

    @staticmethod
    def unknown_query_param_message(name):
        if name == FORMAT_QUERY_PARAM:
            return "Not accepted here: only export endpoints take `format`."
        return "Unknown parameter."

    def initial(self, request, *args, **kwargs):
        self.check_query_params(request)
        getattr(super(), "initial")(request, *args, **kwargs)
