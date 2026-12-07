"""Only a registered, active client is admitted, and each admitted request is counted against it."""

from django.core.exceptions import ImproperlyConfigured
from django.test import TestCase
from rest_framework import generics
from rest_framework.response import Response
from rest_framework.test import APIRequestFactory

from apps.contrib.redis_client_track import create_client_track_cache_key
from apps.entry.models import ExternalApiDump
from apps.external.exceptions import ErrorShapeMixin
from apps.external.permissions import RegisteredClientPermission
from helix.caches import external_api_cache
from utils.factories import ClientFactory

API_TYPE = ExternalApiDump.ExternalApiType.GIDD_COUNTRY_REST


class ClientView(ErrorShapeMixin, generics.GenericAPIView):
    authentication_classes = []
    permission_classes = [RegisteredClientPermission]
    client_api_type = API_TYPE

    def get(self, request):
        return Response({"client": request.client.code})


def get(view_class=ClientView, **params):
    return view_class.as_view()(APIRequestFactory().get("/", params))


class TestRegisteredClientPermission(TestCase):
    ACTIVE, INACTIVE = "v2-active-client", "v2-inactive-client"

    def setUp(self):
        ClientFactory.create(code=self.ACTIVE, is_active=True)
        ClientFactory.create(code=self.INACTIVE, is_active=False)
        external_api_cache.set("client_ids", [self.ACTIVE, self.INACTIVE], None)
        self.track_key = create_client_track_cache_key(API_TYPE, self.ACTIVE)
        external_api_cache.delete(self.track_key)

    def tearDown(self):
        external_api_cache.delete("client_ids")
        external_api_cache.delete(self.track_key)

    def assertForbidden(self, response, message):
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.data, {"errors": [{"parameter": "", "message": message}]})

    def test_registered_client_is_admitted_and_counted(self):
        response = get(client_id=self.ACTIVE)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, {"client": self.ACTIVE})
        get(client_id=self.ACTIVE)
        self.assertEqual(external_api_cache.get(self.track_key), 2)

    def test_missing_client_id(self):
        self.assertForbidden(get(), "`client_id` is required: send the identifier of your registered client.")

    def test_unregistered_client(self):
        self.assertForbidden(get(client_id="nobody"), "Client is not registered.")

    def test_deactivated_client(self):
        self.assertForbidden(get(client_id=self.INACTIVE), "Client is deactivated.")

    def test_refused_request_is_not_counted(self):
        get(client_id="nobody")
        self.assertIsNone(external_api_cache.get(self.track_key))

    def test_view_without_api_type_is_misconfigured(self):
        class View(ClientView):
            client_api_type = None

        request = APIRequestFactory().get("/", {"client_id": self.ACTIVE})
        with self.assertRaises(ImproperlyConfigured):
            RegisteredClientPermission().has_permission(request, View())
