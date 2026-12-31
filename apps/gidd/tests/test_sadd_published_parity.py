import csv
from pathlib import Path

from django.test import TestCase

from apps.country.models import SaddPopulation
from apps.crisis.models import Crisis
from apps.gidd.models import GiddDisplacement, GiddSaddPopulation, IdpsSaddEstimate
from apps.gidd.tasks import build_idps_sadd_estimates
from utils.factories import CountryFactory

PUBLISHED = Path(__file__).parent / "data" / "published_sadd_estimates.csv"
BANDS = {
    "0_4": "zero_to_four",
    "5_11": "five_to_eleven",
    "12_17": "twelve_to_seventeen",
    "18_59": "eighteen_to_fiftynine",
    "60_plus": "sixty_plus",
}
CAUSES = {"conflict": Crisis.CRISIS_TYPE.CONFLICT, "disaster": Crisis.CRISIS_TYPE.DISASTER}


class TestPublishedEstimatesParity(TestCase):
    """The estimates equal the published ones, for the UN WPP 2024 population and the published totals.

    The published bands of both sexes always add up to the displacement total, so the total is read from them.
    """

    maxDiff = 2000

    def test_every_published_row_is_reproduced(self):
        with PUBLISHED.open() as file:
            rows = list(csv.DictReader(file))
        countries = {iso3: CountryFactory.create(iso3=iso3) for iso3 in {row["iso3"] for row in rows}}

        populations = {}
        displacements = []
        published = {}
        for row in rows:
            country = countries[row["iso3"]]
            key = (row["iso3"], int(row["year"]), CAUSES[row["cause"]])
            for sex, column in ((SaddPopulation.Sex.BOTH, "both"), (SaddPopulation.Sex.FEMALE, "female")):
                populations[(country.id, key[1], sex)] = GiddSaddPopulation(
                    country=country,
                    year=key[1],
                    sex=sex,
                    **{field: int(row[f"population_{column}_{band}"]) for band, field in BANDS.items()},
                )
            for sex in ("Both sexes", "Female", "Male"):
                values = tuple(int(row[f"{sex.split()[0].lower()}_{band}"]) for band in BANDS)
                # A row whose bands are all zero is not published.
                if any(values):
                    published[(*key, sex)] = values
            displacements.append(
                GiddDisplacement(
                    country=country,
                    iso3=country.iso3,
                    country_name=country.idmc_short_name,
                    year=key[1],
                    cause=key[2],
                    total_displacement=sum(published[(*key, "Both sexes")]),
                )
            )
        GiddSaddPopulation.objects.bulk_create(populations.values())
        GiddDisplacement.objects.bulk_create(displacements)

        build_idps_sadd_estimates()

        estimates = {
            tuple(row[:4]): tuple(row[4:])
            for row in IdpsSaddEstimate.objects.values_list("iso3", "year", "cause", "sex", *BANDS.values())
        }
        self.assertEqual(len(published), 4694)
        self.assertEqual(estimates, published)

    def test_multiplies_first_and_rounds_an_exact_half_to_even(self):
        country = CountryFactory.create(iso3="TST")
        bands = dict(zip(BANDS.values(), (7, 1, 1, 1, 0)))
        for sex in (SaddPopulation.Sex.BOTH, SaddPopulation.Sex.FEMALE):
            GiddSaddPopulation.objects.create(country=country, year=2020, sex=sex, **bands)
        GiddDisplacement.objects.create(
            country=country, iso3="TST", country_name="Test", year=2020, cause=CAUSES["conflict"], total_displacement=45
        )

        build_idps_sadd_estimates()

        estimates = IdpsSaddEstimate.objects.values_list(*BANDS.values())
        # 45 * 7 / 10 is 31.5, but 7 / 10 * 45 is 31.499999999999996. 45 * 1 / 10 is 4.5.
        self.assertEqual(estimates.get(sex="Female"), (32, 4, 4, 4, 0))
        self.assertEqual(estimates.get(sex="Both sexes"), (32, 4, 4, 5, 0))
