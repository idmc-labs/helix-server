from apps.organization.filters import OrganizationFilter
from apps.organization.models import Organization
from apps.users.enums import USER_ROLE
from utils.factories import OrganizationFactory
from utils.tests import HelixTestCase, create_user_with_role, get_subtype


class TestTypeAndSubtypeInExports(HelixTestCase):
    """The internal exports show the type and the subtype of an organization in separate columns."""

    def setUp(self):
        self.user = create_user_with_role(USER_ROLE.ADMIN.name)
        self.city = OrganizationFactory.create(name="City", source_sub_type=get_subtype("Government", "Local Authorities"))

    def columns(self, sheet, row_id):
        row = next(row for row in sheet["data"] if row["id"] == row_id)
        return {header: row[key] for key, header in sheet["headers"].items() if "ype" in header and key in row}

    def test_organizations(self):
        columns = self.columns(Organization.get_excel_sheets_data(self.user.id, {}), self.city.id)
        self.assertEqual(columns, {"Organization type": "Government", "Organization subtype": "Local Authorities"})


class TestSourceTypeClassificationFilter(HelixTestCase):
    def test_filters_by_the_level_of_the_source_type(self):
        city = OrganizationFactory.create(source_sub_type=get_subtype("Government", "Local Authorities"))
        paper = OrganizationFactory.create(source_sub_type=get_subtype("Media", "Media"))
        ngo = OrganizationFactory.create(source_sub_type=get_subtype("International NGOs", "International NGOs"))
        OrganizationFactory.create(source_sub_type=None)

        def found(*levels):
            return set(OrganizationFilter(data={"source_type_classifications": levels}).qs)

        self.assertEqual(found("LEVEL_1"), {city})
        self.assertEqual(found("LEVEL_2", "LEVEL_3"), {ngo, paper})
