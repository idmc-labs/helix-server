from django.contrib import admin
from django.test import RequestFactory

from apps.entry.models import FigureLocation
from apps.event.models import Event
from apps.users.models import User
from utils.factories import EventFactory, FigureLocationFactory
from utils.tests import HelixTestCase


class TestHawkAdmin(HelixTestCase):
    def setUp(self):
        self.user = User.objects.create_superuser(username="admin", email="admin@example.com", password="admin")

    def _request(self, path):
        request = RequestFactory().get(path)
        request.user = self.user
        request.user.is_verified = lambda: True
        return request

    def test_hawk_fields_are_shown_read_only(self):
        for model, instance, extra_fields in [
            (Event, EventFactory.create(), ["event_narrative_hawk"]),
            (FigureLocation, FigureLocationFactory.create(), []),
        ]:
            model_admin = admin.site._registry[model]
            with self.subTest(model=model.__name__):
                request = self._request("/")
                response = model_admin.change_view(request, str(instance.pk))
                response.render()
                self.assertEqual(response.status_code, 200)
                for field in ["hawk_request_count", "hawk_last_sent", "hawk_processing_needed", *extra_fields]:
                    self.assertIn(field, model_admin.get_readonly_fields(request))
                    self.assertContains(response, f"field-{field}")

    def test_changelist_filters_on_hawk_processing_needed(self):
        for model, factory in [(Event, EventFactory), (FigureLocation, FigureLocationFactory)]:
            factory.create()
            model_admin = admin.site._registry[model]
            with self.subTest(model=model.__name__):
                response = model_admin.changelist_view(self._request("/?hawk_processing_needed__exact=0"))
                response.render()
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, "column-hawk_request_count")
