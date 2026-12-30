import io
import json

import openpyxl
from django.test import TestCase

from apps.crisis.models import Crisis
from apps.entry.models import Figure
from apps.gidd.models import GiddEvent, GiddEventDisplacement, GiddFigure, PublicFigureAnalysis, StatusLog
from apps.gidd.tasks import update_gidd_data
from apps.gidd.views import DisaggregationViewSet, DisasterViewSet
from apps.users.enums import USER_ROLE
from utils.factories import CountryFactory, EntryFactory, EventFactory, FigureFactory, ReportFactory
from utils.tests import create_user_with_role

HEADER = "Hazard source event ID"
VALUE = "2025-9122-SOM"


class GiddHazardSourceEventIdTestCase(TestCase):
    """The hazard source event ID reaches the published tables and the exports."""

    @classmethod
    def setUpTestData(cls):
        country = CountryFactory.create(name="Somalia", iso3="SOM")
        event = EventFactory.create(
            event_type=Crisis.CRISIS_TYPE.DISASTER,
            start_date="2018-01-01",
            end_date="2018-12-31",
            hazard_source_name="GLIDE",
            hazard_source_event_id=VALUE,
        )
        event.countries.add(country)
        figure = FigureFactory.create(
            entry=EntryFactory.create(publish_date="2019-01-01"),
            event=event,
            country=country,
            role=Figure.ROLE.RECOMMENDED,
            category=Figure.FIGURE_CATEGORY_TYPES.NEW_DISPLACEMENT,
            figure_cause=Crisis.CRISIS_TYPE.DISASTER,
            total_figures=500,
            start_date="2018-01-01",
            end_date="2018-12-31",
        )
        ReportFactory.create(is_gidd_report=True, gidd_report_year=2018).figures.add(figure)
        status_log = StatusLog.objects.create(
            triggered_by=create_user_with_role(USER_ROLE.ADMIN.name),
            triggered_at="2018-01-01",
            completed_at="2018-01-01",
            status=StatusLog.Status.PENDING,
        )
        update_gidd_data(status_log.id)

    def data_row(self, workbook, sheet):
        """The first data row, by header."""
        buffer = io.BytesIO()
        workbook.save(buffer)
        rows = list(openpyxl.load_workbook(buffer, read_only=True)[sheet].values)
        return dict(zip(rows[0], rows[1]))

    def test_published_tables(self):
        self.assertEqual(GiddEvent.objects.get().hazard_source_event_id, VALUE)
        self.assertEqual(GiddEventDisplacement.objects.get().hazard_source_event_id, VALUE)

    def test_disaster_export(self):
        workbook = DisasterViewSet()._export(GiddEventDisplacement.objects.all())
        self.assertEqual(self.data_row(workbook, "1_Disaster_Displacement_data")[HEADER], VALUE)

    def test_disaggregated_excel(self):
        workbook = DisaggregationViewSet()._export_disaggregated_excel(
            "probe.xlsx", GiddFigure.objects.all(), PublicFigureAnalysis.objects.none()
        )
        self.assertEqual(self.data_row(workbook, "1_Disaggregated_Data")[HEADER], VALUE)

    def test_disaggregated_geojson(self):
        GiddFigure.objects.update(locations_coordinates=["2.0, 45.3"])
        content = DisaggregationViewSet()._export_disaggregated_geojson("probe.geojson", GiddFigure.objects.all())
        (feature,) = json.loads(b"".join(content))["features"]
        self.assertEqual(feature["properties"][HEADER], VALUE)
