from unittest import mock

from apps.country.models import SaddPopulation
from apps.crisis.models import Crisis
from apps.gidd.models import GiddDisplacement, GiddSaddPopulation, IdpsSaddEstimate, StatusLog
from apps.gidd.tasks import update_gidd_data
from apps.users.enums import USER_ROLE
from utils.factories import CountryFactory, ReportFactory, UserFactory
from utils.tests import HelixGraphQLTestCase, HelixTestCase, create_user_with_role


class TestSaddPublish(HelixTestCase):
    def setUp(self):
        self.user = UserFactory.create()
        self.covered = CountryFactory.create(iso3="NPL", idmc_short_name="Nepal")
        self.uncovered = CountryFactory.create(iso3="TST", idmc_short_name="Testland")
        ReportFactory.create(is_gidd_report=True, gidd_report_year=2023)
        for sex in SaddPopulation.Sex:
            for year in (2022, 2023):
                SaddPopulation.objects.create(
                    country=self.covered,
                    year=year,
                    sex=sex,
                    **dict.fromkeys(SaddPopulation.AGE_BAND_FIELDS, 2 if sex == SaddPopulation.Sex.BOTH else 1),
                )

    def insert_displacement(self):
        for country in (self.covered, self.uncovered):
            GiddDisplacement.objects.create(
                country=country,
                iso3=country.iso3,
                country_name=country.idmc_short_name,
                year=2023,
                cause=Crisis.CRISIS_TYPE.CONFLICT,
                total_displacement=100,
            )

    def publish(self):
        log = StatusLog.objects.create(triggered_by=self.user)
        with mock.patch("apps.gidd.tasks.update_new_gidd_tables", side_effect=self.insert_displacement):
            update_gidd_data(log.id)
        log.refresh_from_db()
        return log

    def test_publish_rebuilds_both_sadd_tables(self):
        for _ in range(2):
            log = self.publish()
            self.assertEqual(log.status, StatusLog.Status.SUCCESS)
            self.assertEqual(GiddSaddPopulation.objects.count(), 3)
            self.assertEqual(IdpsSaddEstimate.objects.count(), 6)
            self.assertEqual(IdpsSaddEstimate.objects.get(iso3="NPL", sex="Both sexes").zero_to_four, 20)
            self.assertEqual(log.sadd_missing_population, [{"iso3": "TST", "country_name": "Testland", "years": [2023]}])

    def test_failed_publish_keeps_previous_sadd_tables(self):
        self.publish()
        before = set(IdpsSaddEstimate.objects.values_list("id", flat=True))
        with mock.patch("apps.gidd.tasks.build_idps_sadd_estimates", side_effect=RuntimeError):
            self.assertEqual(self.publish().status, StatusLog.Status.FAILED)
        self.assertEqual(set(IdpsSaddEstimate.objects.values_list("id", flat=True)), before)
        self.assertEqual(GiddSaddPopulation.objects.count(), 3)


class TestPublishWithoutPopulation(HelixGraphQLTestCase):
    MUTATION = "mutation { giddUpdateData { ok errors } }"

    def setUp(self):
        self.force_login(create_user_with_role(USER_ROLE.ADMIN.name))

    def update_gidd_data(self):
        with mock.patch("apps.gidd.mutations.update_gidd_data.delay"):
            return self.query(self.MUTATION).json()["data"]["giddUpdateData"]

    def test_is_refused_until_a_population_is_active(self):
        population = SaddPopulation.objects.create(
            country=CountryFactory.create(),
            year=2023,
            sex=SaddPopulation.Sex.BOTH,
            is_active=False,
            **dict.fromkeys(SaddPopulation.AGE_BAND_FIELDS, 1),
        )
        content = self.update_gidd_data()
        self.assertFalse(content["ok"])
        self.assertIn("SADD population", str(content["errors"]))
        self.assertFalse(StatusLog.objects.exists())

        SaddPopulation.objects.filter(id=population.id).update(is_active=True)
        self.assertTrue(self.update_gidd_data()["ok"])
        self.assertTrue(StatusLog.objects.exists())
