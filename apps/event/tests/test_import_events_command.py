import tempfile
from datetime import date
from io import StringIO

from django.core.management import call_command
from django.core.management.base import CommandError
from openpyxl import Workbook, load_workbook

from apps.crisis.models import Crisis
from apps.event.management.commands.import_events import Command as ImportEventsCommand
from apps.event.models import ContextOfViolence, Event, OsvSubType, OtherSubType
from utils.factories import (
    CountryFactory,
    DisasterSubTypeFactory,
    EventFactory,
    ViolenceSubTypeFactory,
)
from utils.tests import HelixTestCase


def write_sheet(headers, rows, sheet_name="Data"):
    """Write a temporary .xlsx with the given headers + rows and return its path."""
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.title = sheet_name
    worksheet.append(headers)
    for row in rows:
        worksheet.append([row.get(header) for header in headers])
    tmp = tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False)
    workbook.save(tmp.name)
    return tmp.name


class TestImportEventsCommand(HelixTestCase):
    def setUp(self):
        super().setUp()
        self.country = CountryFactory.create(iso3="NPL", iso2="NP")

    def _event(self, **kwargs):
        defaults = dict(
            start_date=date(2020, 1, 1),
            end_date=date(2020, 2, 1),
            event_narrative="narrative",
            countries=[self.country],
        )
        defaults.update(kwargs)
        return EventFactory.create(**defaults)

    # ----- the editable surface -----

    def test_columns_are_the_flat_event_fields(self):
        columns = ImportEventsCommand().import_columns()
        for field in (
            "id",
            "event_type",
            "violence_sub_type",
            "disaster_sub_type",
            "other_sub_type",
            "osv_sub_type",
            "context_of_violence",
            "countries",
            "hazard_intensity_value",
        ):
            self.assertIn(field, columns)
        for field in ("event_codes", "crisis", "actor", "disaster_sub_category"):
            self.assertNotIn(field, columns)

    # ----- sub types by name -----

    def test_disaster_sub_type_by_name(self):
        event = self._event(event_type=Crisis.CRISIS_TYPE.DISASTER)
        sub_type = DisasterSubTypeFactory.create(name="Flood XYZ")

        path = write_sheet(["id", "disaster_sub_type"], [{"id": event.id, "disaster_sub_type": "Flood XYZ"}])
        call_command("import_events", path)

        event.refresh_from_db()
        self.assertEqual(event.disaster_sub_type, sub_type)
        # The serializer derives the rest of the disaster hierarchy from the sub type.
        self.assertEqual(event.disaster_type, sub_type.type)
        self.assertEqual(Event.objects.count(), 1)  # updated, not created

    def test_violence_sub_type_by_name(self):
        event = self._event(event_type=Crisis.CRISIS_TYPE.CONFLICT)
        sub_type = ViolenceSubTypeFactory.create(name="Communal violence XYZ")

        path = write_sheet(["id", "violence_sub_type"], [{"id": event.id, "violence_sub_type": "Communal violence XYZ"}])
        call_command("import_events", path)

        event.refresh_from_db()
        self.assertEqual(event.violence_sub_type, sub_type)
        self.assertEqual(event.violence, sub_type.violence)

    def test_other_sub_type_by_name(self):
        event = self._event(event_type=Crisis.CRISIS_TYPE.OTHER)
        sub_type = OtherSubType.objects.create(name="Development XYZ")

        path = write_sheet(["id", "other_sub_type"], [{"id": event.id, "other_sub_type": "Development XYZ"}])
        call_command("import_events", path)

        event.refresh_from_db()
        self.assertEqual(event.other_sub_type, sub_type)

    def test_changing_the_cause_clears_the_old_sub_type(self):
        event = self._event(event_type=Crisis.CRISIS_TYPE.CONFLICT)
        sub_type = DisasterSubTypeFactory.create(name="Earthquake XYZ")

        path = write_sheet(
            ["id", "event_type", "disaster_sub_type"],
            [{"id": event.id, "event_type": "DISASTER", "disaster_sub_type": "Earthquake XYZ"}],
        )
        call_command("import_events", path)

        event.refresh_from_db()
        self.assertEqual(event.event_type, Crisis.CRISIS_TYPE.DISASTER)
        self.assertEqual(event.disaster_sub_type, sub_type)
        self.assertIsNone(event.violence_sub_type)

    def test_an_unknown_sub_type_name_is_a_row_error_and_nothing_is_written(self):
        event = self._event(event_type=Crisis.CRISIS_TYPE.DISASTER)
        original = event.disaster_sub_type

        path = write_sheet(["id", "disaster_sub_type"], [{"id": event.id, "disaster_sub_type": "No Such Sub Type"}])
        out = StringIO()
        with self.assertRaises(CommandError):
            call_command("import_events", path, stdout=out)

        self.assertIn("No Such Sub Type", out.getvalue())
        event.refresh_from_db()
        self.assertEqual(event.disaster_sub_type, original)

    def test_countries_by_iso3(self):
        event = self._event(event_type=Crisis.CRISIS_TYPE.DISASTER)
        india = CountryFactory.create(iso3="IND", iso2="IN")

        path = write_sheet(["id", "countries"], [{"id": event.id, "countries": "NPL;IND"}])
        call_command("import_events", path)

        self.assertEqual(set(event.countries.all()), {self.country, india})

    def test_conflict_fields_by_name(self):
        event = self._event(event_type=Crisis.CRISIS_TYPE.CONFLICT)
        osv = OsvSubType.objects.create(name="OSV XYZ")
        context = ContextOfViolence.objects.create(name="Context XYZ")

        path = write_sheet(
            ["id", "osv_sub_type", "context_of_violence"],
            [{"id": event.id, "osv_sub_type": "OSV XYZ", "context_of_violence": "Context XYZ"}],
        )
        call_command("import_events", path)

        event.refresh_from_db()
        self.assertEqual(event.osv_sub_type, osv)
        self.assertEqual(list(event.context_of_violence.all()), [context])

    # ----- template -----

    def test_the_template_lists_the_sub_type_columns(self):
        tmp = tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False)
        call_command("import_events", make_template=tmp.name, stdout=StringIO())
        headers = [cell.value for cell in load_workbook(tmp.name)["Data"][1]]
        for field in ("violence_sub_type", "disaster_sub_type", "other_sub_type"):
            self.assertIn(field, headers)
