"""Every error a view raises answers `{"errors": [{"parameter", "message"}]}` with an allowed status."""

from django.http import Http404
from django.test import SimpleTestCase
from rest_framework import exceptions
from rest_framework.test import APIRequestFactory
from rest_framework.views import APIView

from apps.external.exceptions import ErrorShapeMixin, ServiceUnavailable, flatten_errors


def view_raising(exc, mixin=True):
    bases = (ErrorShapeMixin, APIView) if mixin else (APIView,)

    def get(self, request):
        raise exc

    return type("RaisingView", bases, {"get": get, "authentication_classes": [], "permission_classes": []}).as_view()


def call(exc, mixin=True):
    return view_raising(exc, mixin)(APIRequestFactory().get("/"))


class TestErrorShape(SimpleTestCase):
    def assertErrors(self, response, status_code, errors):
        self.assertEqual(response.status_code, status_code)
        self.assertEqual(response.data, {"errors": errors})

    def test_validation_error_names_each_parameter(self):
        response = call(
            exceptions.ValidationError({"limit": ["Must be between 1 and 100."], "sort": ["Bad key.", "Other."]})
        )
        self.assertErrors(
            response,
            400,
            [
                {"parameter": "limit", "message": "Must be between 1 and 100."},
                {"parameter": "sort", "message": "Bad key."},
                {"parameter": "sort", "message": "Other."},
            ],
        )

    def test_validation_error_without_parameter(self):
        self.assertErrors(
            call(exceptions.ValidationError("Bad request.")), 400, [{"parameter": "", "message": "Bad request."}]
        )
        self.assertErrors(
            call(exceptions.ValidationError({"non_field_errors": ["Bad combination."]})),
            400,
            [{"parameter": "", "message": "Bad combination."}],
        )

    def test_not_found(self):
        self.assertErrors(call(Http404()), 404, [{"parameter": "", "message": "Not found."}])

    def test_permission_denied(self):
        self.assertErrors(
            call(exceptions.PermissionDenied("Client is not registered.")),
            403,
            [{"parameter": "", "message": "Client is not registered."}],
        )

    def test_unauthenticated_is_403_without_challenge(self):
        response = call(exceptions.AuthenticationFailed())
        self.assertEqual(response.status_code, 403)
        self.assertNotIn("WWW-Authenticate", response)

    def test_other_client_errors_fold_into_400(self):
        for exc in (exceptions.MethodNotAllowed("POST"), exceptions.NotAcceptable(), exceptions.Throttled()):
            with self.subTest(exc=type(exc).__name__):
                response = call(exc)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.data["errors"][0]["parameter"], "")

    def test_service_unavailable_sets_retry_after(self):
        response = call(ServiceUnavailable(retry_after=30))
        self.assertErrors(response, 503, [{"parameter": "", "message": ServiceUnavailable.default_detail}])
        self.assertEqual(response["Retry-After"], "30")

    def test_unhandled_exception_is_500_and_logged(self):
        with self.assertLogs("apps.external.exceptions", level="ERROR"):
            response = call(RuntimeError("secret detail"))
        self.assertErrors(response, 500, [{"parameter": "", "message": "A server error occurred."}])

    def test_api_exception_with_5xx_hides_detail(self):
        exc = exceptions.APIException("db password leaked")
        self.assertErrors(call(exc), 500, [{"parameter": "", "message": "A server error occurred."}])

    def test_nested_detail_is_dotted(self):
        self.assertEqual(
            flatten_errors({"filter": {"year": ["Bad year."]}}),
            [{"parameter": "filter.year", "message": "Bad year."}],
        )


class TestV1ErrorShapeUnchanged(SimpleTestCase):
    """Guard: a view without the mixin keeps DRF's default shape."""

    def test_v1_shape(self):
        response = call(exceptions.ValidationError({"limit": ["Bad."]}), mixin=False)
        self.assertEqual(response.data, {"limit": ["Bad."]})
