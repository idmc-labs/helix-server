"""The internal figure and entry exports show each source's type and subtype in separate columns,
like the GIDD disaggregated downloads."""

from apps.common.utils import EXTERNAL_ARRAY_SEPARATOR
from apps.entry.documents import readme_data_raw
from apps.entry.models import Entry, Figure
from apps.users.enums import USER_ROLE
from utils.factories import EntryFactory, EventFactory, FigureFactory, OrganizationFactory
from utils.tests import HelixTestCase, create_user_with_role, get_subtype


class TestExportSourceTypes(HelixTestCase):
    def setUp(self):
        self.ministry = OrganizationFactory.create(
            name="Ministry", source_sub_type=get_subtype("Government", "National Government")
        )
        # "Other" is a subtype of both Government and Civilians.
        self.government_other = OrganizationFactory.create(name="Agency", source_sub_type=get_subtype("Government", "Other"))
        self.civilian_other = OrganizationFactory.create(name="Group", source_sub_type=get_subtype("Civilians", "Other"))
        self.no_type = OrganizationFactory.create(name="Unknown", source_sub_type=None)
        self.entry = EntryFactory.create()

    def figure(self, *sources):
        figure = FigureFactory.create(entry=self.entry, event=EventFactory.create())
        figure.sources.set(sources)
        return figure

    def figure_row(self, figure):
        data = Figure.get_figure_excel_sheets_data(Figure.objects.filter(id=figure.id))
        self.assertEqual(data["headers"]["sources_type"], "Sources type")
        self.assertEqual(data["headers"]["sources_sub_type"], "Sources subtype")
        (row,) = data["data"]
        return data["transformer"](row)

    def entry_row(self):
        data = Entry.get_excel_sheets_data(create_user_with_role(USER_ROLE.ADMIN.name).id, {})
        self.assertEqual(data["headers"]["source_sub_types"], "Source subtypes")
        self.assertEqual(data["headers"]["publisher_sub_types"], "Publisher subtypes")
        (row,) = [row for row in data["data"] if row["id"] == self.entry.id]
        return data["transformer"](row)

    def assertNames(self, value, names):
        self.assertEqual(sorted(value.split(EXTERNAL_ARRAY_SEPARATOR)), sorted(names))

    def test_figure_export(self):
        row = self.figure_row(self.figure(self.ministry, self.civilian_other))
        self.assertNames(row["sources_type"], ["Government", "Civilians"])
        self.assertNames(row["sources_sub_type"], ["National Government", "Other"])

    def test_figure_export_tells_other_subtypes_apart_by_type(self):
        self.assertEqual(self.figure_row(self.figure(self.government_other))["sources_type"], "Government")
        self.assertEqual(self.figure_row(self.figure(self.civilian_other))["sources_type"], "Civilians")

    def test_figure_export_source_without_type(self):
        row = self.figure_row(self.figure(self.no_type))
        self.assertFalse(row["sources_type"])
        self.assertFalse(row["sources_sub_type"])

    def test_figure_export_readme_describes_the_subtype(self):
        self.assertIn("Sources subtype", [column[0] for column in readme_data_raw])

    def test_entry_export(self):
        self.figure(self.ministry)
        self.figure(self.civilian_other)
        self.entry.publishers.set([self.government_other])
        row = self.entry_row()
        self.assertNames(row["source_types"], ["Government", "Civilians"])
        self.assertNames(row["source_sub_types"], ["National Government", "Other"])
        self.assertEqual(row["publisher_types"], "Government")
        self.assertEqual(row["publisher_sub_types"], "Other")
