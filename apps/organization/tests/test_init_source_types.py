from io import StringIO

from django.core.management import call_command
from django.test import TestCase

from apps.organization.constants import SOURCE_TYPES
from apps.organization.models import Organization, SourceSubType, SourceType
from utils.factories import OrganizationFactory
from utils.tests import get_subtype

TYPE_COUNT = len(SOURCE_TYPES)
SUB_TYPE_COUNT = sum(len(sub_types) for _, sub_types in SOURCE_TYPES.values())


class InitSourceTypesCommandTest(TestCase):
    def _run(self, *args) -> str:
        out = StringIO()
        call_command("init_source_types", *args, stdout=out)
        return out.getvalue()

    def _taxonomy(self):
        return {
            source_type.name: (source_type.level.value, set(source_type.sub_types.values_list("name", flat=True)))
            for source_type in SourceType.objects.all()
        }

    def test_creates_the_taxonomy_on_an_empty_db(self):
        SourceSubType.objects.all().delete()
        SourceType.objects.all().delete()

        output = self._run()

        self.assertEqual(self._taxonomy(), {name: (level, set(subs)) for name, (level, subs) in SOURCE_TYPES.items()})
        self.assertIn(f"Source types: created {TYPE_COUNT}, updated 0, unchanged 0", output)
        self.assertIn(f"Source subtypes: created {SUB_TYPE_COUNT}, updated 0, unchanged 0", output)

    def test_a_second_run_changes_nothing(self):
        self._run()

        output = self._run()

        self.assertIn(f"Source types: created 0, updated 0, unchanged {TYPE_COUNT}", output)
        self.assertIn(f"Source subtypes: created 0, updated 0, unchanged {SUB_TYPE_COUNT}", output)

    def test_updates_a_changed_level_and_keeps_the_organizations(self):
        organization = OrganizationFactory.create(source_sub_type=get_subtype("Media", "Media"))
        self._run()
        SourceType.objects.filter(name="Media").update(level=SourceType.SOURCE_TYPE_CLASSIFICATION.LEVEL_1)

        self.assertIn("Source types: created 0, updated 1", self._run("--dry-run"))
        self.assertEqual(SourceType.objects.get(name="Media").level, SourceType.SOURCE_TYPE_CLASSIFICATION.LEVEL_1)

        self._run()

        sub_type = Organization.objects.get(id=organization.id).source_sub_type
        self.assertEqual(sub_type, organization.source_sub_type)
        self.assertEqual(sub_type.source_type.level, SourceType.SOURCE_TYPE_CLASSIFICATION.LEVEL_3)
