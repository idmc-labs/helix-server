"""The rounding rule, null rows and year coverage of the SADD estimates."""

from django.test import TestCase

from apps.country.models import SaddPopulation
from apps.crisis.models import Crisis
from apps.gidd.models import GiddDisplacement, GiddSaddPopulation, IdpsSaddEstimate
from apps.gidd.tasks import build_gidd_sadd_population, build_idps_sadd_estimates
from utils.factories import CountryFactory


def _make_sadd_pop(country, year, sex, bands):
    return GiddSaddPopulation.objects.create(
        country=country,
        year=year,
        sex=sex,
        zero_to_four=bands[0],
        five_to_eleven=bands[1],
        twelve_to_seventeen=bands[2],
        eighteen_to_fiftynine=bands[3],
        sixty_plus=bands[4],
    )


def _make_displacement(country, year, cause, total):
    return GiddDisplacement.objects.create(
        country=country,
        iso3=country.iso3,
        country_name=country.idmc_short_name,
        year=year,
        cause=cause,
        total_displacement=total,
    )


class TestRoundingRule(TestCase):
    """The rounding rule is: round(total_displacement * band_pop / total_both_pop).

    Python's round() uses banker's rounding (half-to-even), which matches R's round().
    This test pins that exact formula so a change to it fails explicitly.
    """

    def setUp(self):
        self.country = CountryFactory.create(iso3="TST")
        # Population: BOTH total = 1000 so proportions are exact fractions.
        # BOTH bands: 100, 200, 300, 250, 150  (sum=1000)
        # MALE bands: 50,  100, 150, 130,  70  (sum=500)
        # FEMALE bands:50, 100, 150, 120,  80  (sum=500)
        for sex, bands in [
            (SaddPopulation.Sex.BOTH, [100, 200, 300, 250, 150]),
            (SaddPopulation.Sex.MALE, [50, 100, 150, 130, 70]),
            (SaddPopulation.Sex.FEMALE, [50, 100, 150, 120, 80]),
        ]:
            _make_sadd_pop(self.country, 2020, sex, bands)

        _make_displacement(self.country, 2020, Crisis.CRISIS_TYPE.CONFLICT, 500)

    def test_both_sex_estimates_use_total_both_as_denominator(self):
        build_idps_sadd_estimates()
        row = IdpsSaddEstimate.objects.get(year=2020, sex="Both sexes", cause=Crisis.CRISIS_TYPE.CONFLICT)
        # 500 * 100/1000 = 50, 500 * 200/1000 = 100, etc.
        self.assertEqual(row.zero_to_four, 50)
        self.assertEqual(row.five_to_eleven, 100)
        self.assertEqual(row.twelve_to_seventeen, 150)
        self.assertEqual(row.eighteen_to_fiftynine, 125)
        self.assertEqual(row.sixty_plus, 75)

    def test_male_sex_estimates_use_total_both_as_denominator(self):
        build_idps_sadd_estimates()
        row = IdpsSaddEstimate.objects.get(year=2020, sex="Male", cause=Crisis.CRISIS_TYPE.CONFLICT)
        # 500 * 50/1000 = 25, etc.
        self.assertEqual(row.zero_to_four, 25)
        self.assertEqual(row.five_to_eleven, 50)
        self.assertEqual(row.twelve_to_seventeen, 75)
        self.assertEqual(row.eighteen_to_fiftynine, 65)
        self.assertEqual(row.sixty_plus, 35)

    def test_male_derived_as_both_minus_female(self):
        """Male band values are overwritten to equal Both - Female after derivation.

        Tests that the male row values reflect the formula male = both - female,
        not the independently computed male proportions.
        """
        GiddSaddPopulation.objects.all().delete()
        GiddDisplacement.objects.all().delete()
        # Both bands: 100, 200, 300, 250, 150  (sum=1000)
        # Female bands: 50, 100, 150, 100, 100  (sum=500)
        # Male bands: 50, 100, 150, 130,  70   (sum=500, used only for creation)
        _make_sadd_pop(self.country, 2021, SaddPopulation.Sex.BOTH, [100, 200, 300, 250, 150])
        _make_sadd_pop(self.country, 2021, SaddPopulation.Sex.FEMALE, [50, 100, 150, 100, 100])
        _make_sadd_pop(self.country, 2021, SaddPopulation.Sex.MALE, [50, 100, 150, 130, 70])
        _make_displacement(self.country, 2021, Crisis.CRISIS_TYPE.CONFLICT, 500)
        build_idps_sadd_estimates()

        both = IdpsSaddEstimate.objects.get(year=2021, sex="Both sexes", cause=Crisis.CRISIS_TYPE.CONFLICT)
        # 500 * band / 1000  =>  50, 100, 150, 125, 75
        self.assertEqual(both.zero_to_four, 50)
        self.assertEqual(both.five_to_eleven, 100)
        self.assertEqual(both.twelve_to_seventeen, 150)
        self.assertEqual(both.eighteen_to_fiftynine, 125)
        self.assertEqual(both.sixty_plus, 75)

        female = IdpsSaddEstimate.objects.get(year=2021, sex="Female", cause=Crisis.CRISIS_TYPE.CONFLICT)
        # 500 * band / 1000 =>  25, 50, 75, 50, 50
        self.assertEqual(female.zero_to_four, 25)
        self.assertEqual(female.five_to_eleven, 50)
        self.assertEqual(female.twelve_to_seventeen, 75)
        self.assertEqual(female.eighteen_to_fiftynine, 50)
        self.assertEqual(female.sixty_plus, 50)

        male = IdpsSaddEstimate.objects.get(year=2021, sex="Male", cause=Crisis.CRISIS_TYPE.CONFLICT)
        # Male = Both - Female = [50-25, 100-50, 150-75, 125-50, 75-50] = [25, 50, 75, 75, 25]
        self.assertEqual(male.zero_to_four, 25)
        self.assertEqual(male.five_to_eleven, 50)
        self.assertEqual(male.twelve_to_seventeen, 75)
        self.assertEqual(male.eighteen_to_fiftynine, 75)  # overwritten from 65
        self.assertEqual(male.sixty_plus, 25)  # overwritten from 35

    def test_female_sex_estimates_use_total_both_as_denominator(self):
        build_idps_sadd_estimates()
        row = IdpsSaddEstimate.objects.get(year=2020, sex="Female", cause=Crisis.CRISIS_TYPE.CONFLICT)
        self.assertEqual(row.zero_to_four, 25)
        self.assertEqual(row.five_to_eleven, 50)
        self.assertEqual(row.twelve_to_seventeen, 75)
        self.assertEqual(row.eighteen_to_fiftynine, 60)
        self.assertEqual(row.sixty_plus, 40)

    def test_all_rounded_bands_zero_puts_the_total_in_18_59(self):
        GiddSaddPopulation.objects.all().delete()
        GiddDisplacement.objects.all().delete()
        # BOTH: bands sum=3
        _make_sadd_pop(self.country, 2021, SaddPopulation.Sex.BOTH, [1, 1, 1, 0, 0])
        _make_sadd_pop(self.country, 2021, SaddPopulation.Sex.MALE, [1, 1, 1, 0, 0])
        _make_sadd_pop(self.country, 2021, SaddPopulation.Sex.FEMALE, [0, 0, 0, 0, 0])
        _make_displacement(self.country, 2021, Crisis.CRISIS_TYPE.CONFLICT, 1)
        build_idps_sadd_estimates()
        row = IdpsSaddEstimate.objects.get(year=2021, sex="Both sexes")
        # round(1 * 1/3) = round(0.333…) = 0
        self.assertEqual(row.zero_to_four, 0)
        # round(1 * 1/3) = 0 for each of zero_to_four, five_to_eleven, twelve_to_seventeen
        self.assertEqual(row.five_to_eleven, 0)
        # Rounded bands sum to 0, so the balancing residual (1 - 0 = 1) is added to 18-59
        self.assertEqual(row.eighteen_to_fiftynine, 1)
        self.assertEqual(row.sixty_plus, 0)

        # Male = Both - Female, and Female is all zeros here, so Male mirrors Both
        male = IdpsSaddEstimate.objects.get(year=2021, sex="Male", cause=Crisis.CRISIS_TYPE.CONFLICT)
        self.assertEqual(male.zero_to_four, 0)
        self.assertEqual(male.five_to_eleven, 0)
        self.assertEqual(male.eighteen_to_fiftynine, 1)
        self.assertEqual(male.sixty_plus, 0)

    def test_balancing_adjusts_eighteen_to_fiftynine(self):
        """When rounded band sums diverge from total_displacement, the residual
        is absorbed by the 18-59 band so the Both sexes sum matches exactly.
        """
        GiddSaddPopulation.objects.all().delete()
        GiddDisplacement.objects.all().delete()
        # Both bands sum = 9; total_displacement = 10 -> residual 1 -> 18-59 gets +1
        # BOTH: [3, 3, 3, 0, 0] sum=9
        # FEMALE: mirror BOTH for simplicity
        _make_sadd_pop(self.country, 2021, SaddPopulation.Sex.BOTH, [3, 3, 3, 0, 0])
        _make_sadd_pop(self.country, 2021, SaddPopulation.Sex.FEMALE, [3, 3, 3, 0, 0])
        _make_sadd_pop(self.country, 2021, SaddPopulation.Sex.MALE, [3, 3, 3, 0, 0])
        _make_displacement(self.country, 2021, Crisis.CRISIS_TYPE.CONFLICT, 10)
        build_idps_sadd_estimates()

        both = IdpsSaddEstimate.objects.get(year=2021, sex="Both sexes", cause=Crisis.CRISIS_TYPE.CONFLICT)
        # Initial rounded: round(10 * 3/9) = round(3.33) = 3 for first three; 0 for last two
        # Sum = 9, so adjustment = 10 - 9 = 1 added to 18-59
        self.assertEqual(both.zero_to_four, 3)
        self.assertEqual(both.five_to_eleven, 3)
        self.assertEqual(both.twelve_to_seventeen, 3)
        self.assertEqual(both.eighteen_to_fiftynine, 1)  # 0 + adjustment
        self.assertEqual(both.sixty_plus, 0)
        self.assertEqual(
            sum(
                [
                    both.zero_to_four,
                    both.five_to_eleven,
                    both.twelve_to_seventeen,
                    both.eighteen_to_fiftynine,
                    both.sixty_plus,
                ]
            ),
            10,
        )

    def test_three_sex_rows_created_per_country_year_cause(self):
        build_idps_sadd_estimates()
        self.assertEqual(IdpsSaddEstimate.objects.filter(year=2020).count(), 3)
        sexes = set(IdpsSaddEstimate.objects.values_list("sex", flat=True))
        self.assertEqual(sexes, {"Both sexes", "Male", "Female"})


class TestSkippedRows(TestCase):
    def setUp(self):
        self.country = CountryFactory.create(iso3="TST")
        _make_sadd_pop(self.country, 2020, SaddPopulation.Sex.BOTH, [3, 3, 3, 3, 3])
        _make_sadd_pop(self.country, 2020, SaddPopulation.Sex.FEMALE, [0, 0, 0, 1, 0])

    def test_cause_other_has_no_estimates(self):
        _make_displacement(self.country, 2020, Crisis.CRISIS_TYPE.OTHER, 100)
        build_idps_sadd_estimates()
        self.assertFalse(IdpsSaddEstimate.objects.exists())

    def test_rows_with_only_zeros_are_left_out(self):
        _make_displacement(self.country, 2020, Crisis.CRISIS_TYPE.DISASTER, 5)
        _make_displacement(self.country, 2020, Crisis.CRISIS_TYPE.CONFLICT, 0)
        build_idps_sadd_estimates()
        self.assertEqual(
            set(IdpsSaddEstimate.objects.values_list("cause", "sex")),
            {(Crisis.CRISIS_TYPE.DISASTER, "Both sexes"), (Crisis.CRISIS_TYPE.DISASTER, "Male")},
        )


class TestNullRows(TestCase):
    """A country-year with displacement but no population gets null age bands."""

    def setUp(self):
        self.country = CountryFactory.create(iso3="TST")
        _make_displacement(self.country, 2020, Crisis.CRISIS_TYPE.CONFLICT, 1000)
        # No GiddSaddPopulation rows for this country-year.

    def test_null_estimates_created_for_all_three_sexes(self):
        build_idps_sadd_estimates()
        rows = IdpsSaddEstimate.objects.filter(year=2020)
        self.assertEqual(rows.count(), 3)
        for row in rows:
            for band in SaddPopulation.AGE_BAND_FIELDS:
                self.assertIsNone(getattr(row, band), f"{band} should be null for missing population")


class TestAbyei(TestCase):
    def test_uses_the_population_of_sudan(self):
        abyei, sudan = CountryFactory.create(iso3="AB9"), CountryFactory.create(iso3="SDN")
        _make_sadd_pop(sudan, 2020, SaddPopulation.Sex.BOTH, [100, 200, 300, 250, 150])
        _make_sadd_pop(sudan, 2020, SaddPopulation.Sex.FEMALE, [50, 100, 150, 120, 80])
        _make_displacement(abyei, 2020, Crisis.CRISIS_TYPE.CONFLICT, 500)

        build_idps_sadd_estimates()

        estimates = IdpsSaddEstimate.objects.filter(country=abyei).values_list(*SaddPopulation.AGE_BAND_FIELDS)
        self.assertEqual(estimates.get(sex="Both sexes"), (50, 100, 150, 125, 75))
        self.assertEqual(estimates.get(sex="Female"), (25, 50, 75, 60, 40))
        self.assertEqual(estimates.get(sex="Male"), (25, 50, 75, 65, 35))


class TestBuildGiddSaddPopulation(TestCase):
    """build_gidd_sadd_population copies exactly the active rows for the given years."""

    def setUp(self):
        self.country = CountryFactory.create(iso3="TST")

    def _make_active_pop(self, year, sex):
        return SaddPopulation.objects.create(
            country=self.country,
            year=year,
            sex=sex,
            is_active=True,
            zero_to_four=100,
            five_to_eleven=200,
            twelve_to_seventeen=300,
            eighteen_to_fiftynine=250,
            sixty_plus=150,
        )

    def test_copies_active_rows_for_given_years(self):
        self._make_active_pop(2020, SaddPopulation.Sex.BOTH)
        self._make_active_pop(2021, SaddPopulation.Sex.BOTH)
        build_gidd_sadd_population([2020])
        self.assertEqual(GiddSaddPopulation.objects.count(), 1)
        self.assertEqual(GiddSaddPopulation.objects.first().year, 2020)

    def test_skips_years_not_in_gidd_years(self):
        self._make_active_pop(2019, SaddPopulation.Sex.BOTH)
        build_gidd_sadd_population([2020, 2021])
        self.assertEqual(GiddSaddPopulation.objects.count(), 0)

    def test_skips_inactive_rows(self):
        SaddPopulation.objects.create(
            country=self.country,
            year=2020,
            sex=SaddPopulation.Sex.BOTH,
            is_active=False,
            zero_to_four=1,
            five_to_eleven=1,
            twelve_to_seventeen=1,
            eighteen_to_fiftynine=1,
            sixty_plus=1,
        )
        build_gidd_sadd_population([2020])
        self.assertEqual(GiddSaddPopulation.objects.count(), 0)
