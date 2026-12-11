import json

from graphene.utils.str_converters import to_camel_case

from apps.event.models import Event
from apps.hawk.models import HAWK_PROCESSING_FIELDS
from apps.users.enums import USER_ROLE
from helix.schema import schema
from utils.factories import EventFactory
from utils.tests import HelixGraphQLTestCase, create_user_with_role

EVENT_QUERY = "query($id: ID!) { event(id: $id) { id eventNarrativeHawk } }"


class TestHawkFieldsApi(HelixGraphQLTestCase):
    def setUp(self) -> None:
        self.force_login(create_user_with_role(USER_ROLE.MONITORING_EXPERT.name))

    def test_event_narrative_hawk_is_readable(self):
        event = EventFactory.create()
        Event.objects.filter(pk=event.pk).update(event_narrative_hawk="Hawk narrative")
        response = self.query(EVENT_QUERY, variables={"id": str(event.id)})
        self.assertResponseNoErrors(response)
        self.assertEqual(json.loads(response.content)["data"]["event"]["eventNarrativeHawk"], "Hawk narrative")

    def _schema_fields(self, type_name):
        return set(schema.get_type(type_name).fields)

    def test_hawk_fields_are_not_inputs(self):
        hawk_fields = {to_camel_case(name) for name in [*HAWK_PROCESSING_FIELDS, "event_narrative_hawk"]}
        for type_name in ["EventCreateInputType", "EventUpdateInputType", "FigureLocationInputType"]:
            with self.subTest(type_name=type_name):
                self.assertFalse(hawk_fields & self._schema_fields(type_name))

    def test_hawk_bookkeeping_is_not_in_output_types(self):
        hawk_fields = {to_camel_case(name) for name in HAWK_PROCESSING_FIELDS}
        for type_name in ["EventType", "FigureLocationType"]:
            with self.subTest(type_name=type_name):
                self.assertFalse(hawk_fields & self._schema_fields(type_name))
        self.assertIn("eventNarrativeHawk", self._schema_fields("EventType"))
