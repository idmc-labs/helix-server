import importlib

from django.apps import apps as django_apps

from apps.organization.models import Organization, OrganizationKind, SourceSubType, SourceType
from utils.factories import OrganizationFactory
from utils.tests import HelixTestCase

migration = importlib.import_module("apps.organization.migrations.0013_fill_source_sub_types")


class TestFillSourceSubTypesMigration(HelixTestCase):
    def setUp(self):
        migration.remove_source_sub_types(django_apps, None)
        self.kinds = {name: OrganizationKind.objects.create(name=name) for name in migration.KIND_TO_SUB_TYPE}

    def fill(self):
        migration.fill_source_sub_types(django_apps, None)

    def type_of(self, organization):
        organization.refresh_from_db()
        sub_type = organization.source_sub_type
        return sub_type.source_type.name, sub_type.name

    def test_every_kind_gets_its_subtype_and_stays(self):
        organizations = {name: OrganizationFactory.create(organization_kind=kind) for name, kind in self.kinds.items()}
        self.fill()
        self.assertEqual((SourceType.objects.count(), SourceSubType.objects.count()), (7, 20))
        for name, organization in organizations.items():
            self.assertEqual(self.type_of(organization), migration.KIND_TO_SUB_TYPE[name])
            self.assertEqual(organization.organization_kind, self.kinds[name])

    def test_the_kind_of_each_mapped_subtype_is_the_kind_it_comes_from(self):
        self.fill()
        for name, (type_name, sub_type_name) in migration.KIND_TO_SUB_TYPE.items():
            sub_type = SourceSubType.objects.get(source_type__name=type_name, name=sub_type_name)
            self.assertEqual(sub_type.organization_kind, self.kinds[name])
        self.assertFalse(SourceSubType.objects.filter(organization_kind=None).exists())

    def test_an_organization_with_no_kind_is_unclassified(self):
        organization = OrganizationFactory.create(organization_kind=None)
        self.fill()
        self.assertEqual(self.type_of(organization), ("Other", "Unclassified"))
        self.assertIsNone(organization.organization_kind)

    def test_archived_organizations_are_included(self):
        organization = OrganizationFactory.create(organization_kind=self.kinds["Media"])
        organization.delete()
        self.fill()
        self.assertEqual(self.type_of(organization), ("Media", "Media"))

    def test_kind_names_are_matched_loosely(self):
        self.kinds["Media"].delete()
        kind = OrganizationKind.objects.create(name=" MEDIA\xa0")
        organization = OrganizationFactory.create(organization_kind=kind)
        self.fill()
        self.assertEqual(self.type_of(organization), ("Media", "Media"))

    def test_an_unmapped_kind_in_use_is_refused(self):
        OrganizationFactory.create(organization_kind=OrganizationKind.objects.create(name="Think Tank"))
        with self.assertRaisesMessage(RuntimeError, "Think Tank"):
            self.fill()

    def test_it_can_be_reversed(self):
        organization = OrganizationFactory.create(organization_kind=self.kinds["Media"])
        self.fill()
        migration.remove_source_sub_types(django_apps, None)
        self.assertFalse(SourceType.objects.exists())
        self.assertEqual(Organization.objects.get(id=organization.id).organization_kind, self.kinds["Media"])
