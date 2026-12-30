from django.test import TestCase

from apps.crisis.models import Crisis
from apps.entry.models import Figure
from apps.gidd.models import GiddFigure, StatusLog
from apps.gidd.tasks import update_gidd_data
from apps.users.enums import USER_ROLE
from utils.factories import (
    CountryFactory,
    EntryFactory,
    EventFactory,
    FigureFactory,
    ReportFactory,
    ViolenceFactory,
    ViolenceSubTypeFactory,
)
from utils.tests import create_user_with_role


class GiddFigureViolenceIdTestCase(TestCase):
    """The violence filters of the disaggregation list and exports read these ids."""

    def test_generation_writes_violence_ids(self):
        user = create_user_with_role(USER_ROLE.ADMIN.name)
        country = CountryFactory(name="Nepal", iso3="NEP")
        violence = ViolenceFactory.create(name="IAC")
        violence_sub_type = ViolenceSubTypeFactory.create(violence=violence, name="IAC sub")
        event = EventFactory.create(
            event_type=Crisis.CRISIS_TYPE.CONFLICT,
            start_date="2018-01-01",
            end_date="2018-12-31",
            violence=violence,
            violence_sub_type=violence_sub_type,
        )
        event.countries.add(country)
        figure = FigureFactory.create(
            entry=EntryFactory.create(publish_date="2019-01-01"),
            event=event,
            country=country,
            role=Figure.ROLE.RECOMMENDED,
            category=Figure.FIGURE_CATEGORY_TYPES.NEW_DISPLACEMENT,
            figure_cause=Crisis.CRISIS_TYPE.CONFLICT,
            violence=violence,
            violence_sub_type=violence_sub_type,
            total_figures=500,
            start_date="2018-01-01",
            end_date="2018-12-31",
        )
        report = ReportFactory.create(is_gidd_report=True, gidd_report_year=2018)
        report.figures.add(figure)
        status_log = StatusLog.objects.create(
            triggered_by=user,
            triggered_at="2018-01-01",
            completed_at="2018-01-01",
            status=StatusLog.Status.PENDING,
        )

        update_gidd_data(status_log.id)

        status_log.refresh_from_db()
        assert status_log.status == StatusLog.Status.SUCCESS

        gidd_figure = GiddFigure.objects.get(figure_raw_id=figure.id)
        assert gidd_figure.violence_id == violence.id
        assert gidd_figure.violence_sub_type_id == violence_sub_type.id
        assert gidd_figure.violence_name == violence.name
        assert gidd_figure.violence_sub_type_name == violence_sub_type.name
