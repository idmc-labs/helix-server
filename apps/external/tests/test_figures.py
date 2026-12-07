"""Figures keep an unreported value (null) apart from a reported zero (0), rounded figures included."""

from django.test import SimpleTestCase, TestCase

from apps.crisis.models import Crisis
from apps.external.figures import RoundedFigureField, round_figure, rounded_figure
from apps.gidd.models import GiddDisplacement
from utils.factories import CountryFactory


class TestRoundFigure(SimpleTestCase):
    def test_null_and_zero_stay_apart(self):
        self.assertIsNone(round_figure(None))
        self.assertEqual(round_figure(0), 0)

    def test_other_values_round_as_v1(self):
        for raw, rounded in ((7, 7), (100, 100), (149, 150), (1234, 1200), (12345, 12000), (-149, -150)):
            with self.subTest(raw=raw):
                self.assertEqual(round_figure(raw), rounded)

    def test_serializer_field(self):
        field = RoundedFigureField()
        self.assertEqual(field.to_representation(0), 0)
        self.assertEqual(field.to_representation(1234), 1200)
        self.assertTrue(field.read_only)
        self.assertTrue(field.allow_null)


class TestRoundedFigureExpression(TestCase):
    def test_db_rounding_matches_python(self):
        country = CountryFactory.create(iso3="NPL", iso2="NP", idmc_short_name="Nepal")
        raws = [None, 0, 7, 100, 149, 155, 1234, 9950, 12345, 12500]
        for index, raw in enumerate(raws):
            GiddDisplacement.objects.create(
                country=country,
                iso3=country.iso3,
                country_name=country.idmc_short_name,
                year=2000 + index,
                cause=Crisis.CRISIS_TYPE.CONFLICT,
                new_displacement=raw,
            )
        rows = GiddDisplacement.objects.annotate(rounded=rounded_figure("new_displacement")).order_by("year")
        rounded = [row.rounded for row in rows]
        self.assertEqual(rounded, [round_figure(raw) for raw in raws])
        self.assertEqual(rounded[:2], [None, 0])
