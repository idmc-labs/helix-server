from apps.crisis.models import Crisis
from apps.entry.models import Entry, Figure
from apps.organization.filters import OrganizationFilter
from apps.organization.models import Organization
from apps.users.enums import USER_ROLE
from utils.factories import EntryFactory, EventFactory, FigureFactory, OrganizationFactory
from utils.tests import HelixTestCase, create_user_with_role, get_subtype


class TestTypeAndSubtypeInExports(HelixTestCase):
    """The internal exports show the type and the subtype of an organization in separate columns."""

    def setUp(self):
        self.user = create_user_with_role(USER_ROLE.ADMIN.name)
        self.city = OrganizationFactory.create(name="City", organization_kind=get_subtype("Government", "Local Authorities"))
        self.paper = OrganizationFactory.create(name="Paper", organization_kind=get_subtype("Media", "Media"))
        entry = EntryFactory.create()
        entry.publishers.set([self.paper])
        self.figure = FigureFactory.create(
            entry=entry, event=EventFactory.create(), figure_cause=Crisis.CRISIS_TYPE.CONFLICT, role=Figure.ROLE.RECOMMENDED
        )
        self.figure.sources.set([self.city])

    def columns(self, sheet, row_id):
        row = next(row for row in sheet["data"] if row["id"] == row_id)
        return {header: row[key] for key, header in sheet["headers"].items() if "ype" in header and key in row}

    def test_organizations(self):
        columns = self.columns(Organization.get_excel_sheets_data(self.user.id, {}), self.city.id)
        self.assertEqual(columns, {"Organization type": "Government", "Organization subtype": "Local Authorities"})

    def test_figures(self):
        sheet = Figure.get_figure_excel_sheets_data(Figure.objects.filter(id=self.figure.id))
        columns = self.columns(sheet, self.figure.id)
        self.assertEqual(columns["Sources type"], "Government")
        self.assertEqual(columns["Sources subtype"], "Local Authorities")

    def test_entries(self):
        columns = self.columns(Entry.get_excel_sheets_data(self.user.id, {}), self.figure.entry_id)
        self.assertEqual(columns["Source types"], "Government")
        self.assertEqual(columns["Source subtypes"], "Local Authorities")
        self.assertEqual(columns["Publisher types"], "Media")
        self.assertEqual(columns["Publisher subtypes"], "Media")


class TestSourceTypeClassificationFilter(HelixTestCase):
    def test_filters_by_the_level_of_the_source_type(self):
        city = OrganizationFactory.create(organization_kind=get_subtype("Government", "Local Authorities"))
        paper = OrganizationFactory.create(organization_kind=get_subtype("Media", "Media"))
        ngo = OrganizationFactory.create(organization_kind=get_subtype("International NGOs", "International NGOs"))
        OrganizationFactory.create(organization_kind=None)

        def found(*levels):
            return set(OrganizationFilter(data={"source_type_classifications": levels}).qs)

        self.assertEqual(found("LEVEL_1"), {city})
        self.assertEqual(found("LEVEL_2", "LEVEL_3"), {ngo, paper})
