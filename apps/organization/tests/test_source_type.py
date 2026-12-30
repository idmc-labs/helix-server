import json

from django.db.models import ProtectedError

from apps.organization.models import Organization, SourceSubType
from apps.users.enums import USER_ROLE
from utils.factories import OrganizationFactory, OrganizationKindFactory, SourceSubTypeFactory
from utils.tests import HelixGraphQLTestCase, HelixTestCase, create_user_with_role, ensure_source_type_taxonomy, get_subtype


class TestSourceTypeProtection(HelixTestCase):
    def test_a_type_or_subtype_in_use_cannot_be_deleted(self):
        sub_type = SourceSubTypeFactory.create()
        OrganizationFactory.create(source_sub_type=sub_type)
        with self.assertRaises(ProtectedError):
            sub_type.source_type.delete()
        with self.assertRaises(ProtectedError):
            sub_type.delete()


class TestSourceTypeQuery(HelixGraphQLTestCase):
    def test_types_and_subtypes(self):
        ensure_source_type_taxonomy()
        self.force_login(create_user_with_role(USER_ROLE.MONITORING_EXPERT.name))
        response = self.query(
            """
            query {
                sourceTypeList(ordering: "level,name") { results { name level levelDisplay } }
                sourceSubTypeList(pageSize: 100) { totalCount results { name sourceType { name level } } }
            }
            """
        )
        self.assertResponseNoErrors(response)
        data = json.loads(response.content)["data"]
        self.assertEqual(len(data["sourceTypeList"]["results"]), 7)
        self.assertIn(
            {"name": "Media", "level": "LEVEL_3", "levelDisplay": "Level 3"},
            data["sourceTypeList"]["results"],
        )
        self.assertEqual(len(data["sourceSubTypeList"]["results"]), 20)
        self.assertIn(
            {"name": "Local Authorities", "sourceType": {"name": "Government", "level": "LEVEL_1"}},
            data["sourceSubTypeList"]["results"],
        )


class TestOrganizationSourceSubType(HelixGraphQLTestCase):
    """Users pick a subtype; the deprecated kind follows from it."""

    create_mutation = """
    mutation ($input: OrganizationCreateInputType!) {
        createOrganization(data: $input) {
            ok
            errors
            result { id sourceSubType { name sourceType { name level } } }
        }
    }
    """
    update_mutation = create_mutation.replace("Create", "Update").replace("createO", "updateO")

    def setUp(self):
        self.force_login(create_user_with_role(USER_ROLE.ADMIN.name))
        self.kind = OrganizationKindFactory.create(name="Local Authority")
        self.sub_type = get_subtype("Government", "Local Authorities")
        SourceSubType.objects.filter(id=self.sub_type.id).update(organization_kind=self.kind)

    def run_mutation(self, mutation, data):
        response = self.query(mutation, input_data=data)
        self.assertResponseNoErrors(response)
        (result,) = json.loads(response.content)["data"].values()
        self.assertTrue(result["ok"], result)
        return result["result"]

    def test_create(self):
        result = self.run_mutation(
            self.create_mutation,
            {"name": "City Hall", "category": "LOCAL", "methodology": "m", "sourceSubType": str(self.sub_type.id)},
        )
        self.assertEqual(
            result["sourceSubType"], {"name": "Local Authorities", "sourceType": {"name": "Government", "level": "LEVEL_1"}}
        )
        self.assertEqual(Organization.objects.get(id=result["id"]).organization_kind, self.kind)

    def test_update_fills_an_empty_kind(self):
        organization = OrganizationFactory.create(source_sub_type=get_subtype("Media", "Media"), organization_kind=None)
        result = self.run_mutation(
            self.update_mutation, {"id": str(organization.id), "sourceSubType": str(self.sub_type.id)}
        )
        self.assertEqual(Organization.objects.get(id=result["id"]).organization_kind, self.kind)

    def test_update_keeps_an_existing_kind(self):
        kind = OrganizationKindFactory.create(name="Media")
        organization = OrganizationFactory.create(source_sub_type=get_subtype("Media", "Media"), organization_kind=kind)
        for data in ({"sourceSubType": str(self.sub_type.id)}, {"name": "Renamed"}, {"sourceSubType": None}):
            with self.subTest(data):
                self.run_mutation(self.update_mutation, {"id": str(organization.id), **data})
                self.assertEqual(Organization.objects.get(id=organization.id).organization_kind, kind)

    def test_the_kind_cannot_be_set(self):
        response = self.query(
            self.create_mutation,
            input_data={"name": "X", "category": "LOCAL", "methodology": "m", "organizationKind": str(self.kind.id)},
        )
        self.assertIn("organizationKind", json.loads(response.content)["errors"][0]["message"])
        self.assertFalse(Organization.objects.filter(name="X").exists())
