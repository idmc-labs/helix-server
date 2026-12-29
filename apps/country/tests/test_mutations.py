import csv
import json
import tempfile
from datetime import date
from io import StringIO

from django.core.management import call_command
from django.utils import timezone

from apps.country.models import HouseholdSize
from apps.users.enums import USER_ROLE
from utils.factories import CountryFactory, EventFactory, FigureFactory, HouseholdSizeFactory
from utils.permissions import PERMISSION_DENIED_MESSAGE
from utils.tests import HelixGraphQLTestCase, create_user_with_role


class TestCreateHouseholdSize(HelixGraphQLTestCase):
    def setUp(self) -> None:
        self.country = CountryFactory.create()
        self.mutation = """
        mutation CreateHouseholdSize($input: HouseholdSizeCreateInputType!) {
            createHouseholdSize(data: $input) {
                ok
                errors
                result {
                    id
                    year
                    size
                    source
                    dataSourceCategory
                    isActive
                    gapFillingMethod
                    createdBy {
                        id
                    }
                }
            }
        }
        """
        self.input = {
            "country": str(self.country.id),
            "year": 2024,
            "size": 4.5,
            "dataSourceCategory": "Census",
            "source": "National statistics office",
            "referenceDate": "2024-06-30",
        }

    def test_valid_household_size_creation(self):
        admin = create_user_with_role(USER_ROLE.ADMIN.name)
        self.force_login(admin)
        response = self.query(self.mutation, input_data=self.input)
        content = json.loads(response.content)

        self.assertResponseNoErrors(response)
        data = content["data"]["createHouseholdSize"]
        self.assertTrue(data["ok"], content)
        self.assertEqual(data["result"]["year"], self.input["year"])
        self.assertEqual(data["result"]["size"], self.input["size"])
        self.assertEqual(data["result"]["gapFillingMethod"], HouseholdSize.GAP_FILLING_METHOD.EXACT_YEAR.name)
        self.assertEqual(data["result"]["createdBy"]["id"], str(admin.id))
        self.assertTrue(data["result"]["isActive"])

    def test_gap_filling_method_is_derived_from_reference_date(self):
        self.force_login(create_user_with_role(USER_ROLE.ADMIN.name))
        for reference_date, expected in [
            ("2020-01-01", HouseholdSize.GAP_FILLING_METHOD.FORWARD_FILLING.name),
            ("2026-01-01", HouseholdSize.GAP_FILLING_METHOD.BACKWARD_FILLING.name),
            (None, None),
        ]:
            response = self.query(self.mutation, input_data={**self.input, "referenceDate": reference_date})
            content = json.loads(response.content)

            self.assertResponseNoErrors(response)
            data = content["data"]["createHouseholdSize"]
            self.assertTrue(data["ok"], content)
            self.assertEqual(data["result"]["gapFillingMethod"], expected)

    def test_active_household_size_creation_deactivates_previous(self):
        old_household_size = HouseholdSizeFactory.create(
            country=self.country,
            year=self.input["year"],
            size=3.0,
            data_source_category="Census",
            source="Old source",
            is_active=True,
        )
        self.force_login(create_user_with_role(USER_ROLE.ADMIN.name))
        response = self.query(self.mutation, input_data=self.input)
        content = json.loads(response.content)

        self.assertResponseNoErrors(response)
        self.assertTrue(content["data"]["createHouseholdSize"]["ok"], content)
        old_household_size.refresh_from_db()
        self.assertFalse(old_household_size.is_active)
        self.assertEqual(old_household_size.size, 3.0)
        active_count = HouseholdSize.objects.filter(country=self.country, year=self.input["year"], is_active=True).count()
        self.assertEqual(active_count, 1)

    def test_invalid_household_size_creation_by_non_admin(self):
        for role in [USER_ROLE.MONITORING_EXPERT, USER_ROLE.GUEST]:
            self.force_login(create_user_with_role(role.name))
            response = self.query(self.mutation, input_data=self.input)
            content = json.loads(response.content)
            self.assertIn(PERMISSION_DENIED_MESSAGE, content["errors"][0]["message"])


class TestCorrectHouseholdSize(HelixGraphQLTestCase):
    """
    Creating a value for a country-year that already has an active value corrects it.
    """

    def setUp(self) -> None:
        self.country = CountryFactory.create()
        self.creator = create_user_with_role(USER_ROLE.ADMIN.name)
        self.household_size = HouseholdSizeFactory.create(
            country=self.country,
            year=2024,
            size=3.0,
            data_source_category="Census",
            source="Old source",
            source_link="https://example.com/old",
            notes="Old notes",
            is_active=True,
            created_by=self.creator,
            last_modified_by=self.creator,
        )
        self.mutation = """
        mutation CreateHouseholdSize($input: HouseholdSizeCreateInputType!) {
            createHouseholdSize(data: $input) {
                ok
                errors
                result {
                    id
                    year
                    size
                    source
                    sourceLink
                    notes
                    isActive
                    referenceDate
                    gapFillingMethod
                    createdBy {
                        id
                    }
                    lastModifiedBy {
                        id
                    }
                }
            }
        }
        """
        self.base_input = {
            "country": str(self.country.id),
            "year": self.household_size.year,
            "size": self.household_size.size,
            "dataSourceCategory": self.household_size.data_source_category,
            "source": self.household_size.source,
            "sourceLink": self.household_size.source_link,
            "notes": self.household_size.notes,
        }
        self.input = {
            **self.base_input,
            "size": 5.2,
            "source": "New source",
            "notes": "Corrected value",
        }

    def test_valid_household_size_correction_archives_old_value(self):
        editor = create_user_with_role(USER_ROLE.ADMIN.name)
        self.force_login(editor)
        response = self.query(self.mutation, input_data=self.input)
        content = json.loads(response.content)

        self.assertResponseNoErrors(response)
        data = content["data"]["createHouseholdSize"]
        self.assertTrue(data["ok"], content)
        # The correction inserts a new active value
        self.assertNotEqual(data["result"]["id"], str(self.household_size.id))
        self.assertTrue(data["result"]["isActive"])
        self.assertEqual(data["result"]["year"], self.household_size.year)
        self.assertEqual(data["result"]["size"], self.input["size"])
        self.assertEqual(data["result"]["source"], self.input["source"])
        # The correction's notes are stored on the new value
        self.assertEqual(data["result"]["notes"], self.input["notes"])
        self.assertEqual(data["result"]["createdBy"]["id"], str(editor.id))
        self.assertEqual(data["result"]["lastModifiedBy"]["id"], str(editor.id))

        # The superseded value keeps its own data and notes
        self.household_size.refresh_from_db()
        self.assertFalse(self.household_size.is_active)
        self.assertEqual(self.household_size.size, 3.0)
        self.assertEqual(self.household_size.source, "Old source")
        self.assertEqual(self.household_size.notes, "Old notes")
        self.assertEqual(self.household_size.last_modified_by, self.creator)
        active_count = HouseholdSize.objects.filter(
            country=self.country, year=self.household_size.year, is_active=True
        ).count()
        self.assertEqual(active_count, 1)

    def test_correction_clears_fields_not_sent(self):
        self.force_login(create_user_with_role(USER_ROLE.ADMIN.name))
        input_data = {**self.base_input}
        del input_data["sourceLink"]
        response = self.query(self.mutation, input_data=input_data)
        content = json.loads(response.content)

        self.assertResponseNoErrors(response)
        data = content["data"]["createHouseholdSize"]
        self.assertTrue(data["ok"], content)
        self.assertIsNone(data["result"]["sourceLink"])
        self.household_size.refresh_from_db()
        self.assertFalse(self.household_size.is_active)
        self.assertEqual(self.household_size.source_link, "https://example.com/old")

    def test_correction_recalculates_gap_filling_method(self):
        HouseholdSize.objects.filter(pk=self.household_size.pk).update(
            reference_date="2024-01-01",
            gap_filling_method=HouseholdSize.GAP_FILLING_METHOD.EXACT_YEAR,
        )
        self.force_login(create_user_with_role(USER_ROLE.ADMIN.name))
        response = self.query(self.mutation, input_data={**self.base_input, "referenceDate": "2021-01-01"})
        content = json.loads(response.content)

        self.assertResponseNoErrors(response)
        data = content["data"]["createHouseholdSize"]
        self.assertTrue(data["ok"], content)
        self.assertEqual(data["result"]["referenceDate"], "2021-01-01")
        self.assertEqual(data["result"]["gapFillingMethod"], HouseholdSize.GAP_FILLING_METHOD.FORWARD_FILLING.name)
        self.household_size.refresh_from_db()
        self.assertFalse(self.household_size.is_active)
        self.assertEqual(self.household_size.gap_filling_method, HouseholdSize.GAP_FILLING_METHOD.EXACT_YEAR)

    def test_correction_of_only_notes_archives_old_value(self):
        self.force_login(create_user_with_role(USER_ROLE.ADMIN.name))
        response = self.query(self.mutation, input_data={**self.base_input, "notes": "New notes"})
        content = json.loads(response.content)

        self.assertResponseNoErrors(response)
        data = content["data"]["createHouseholdSize"]
        self.assertTrue(data["ok"], content)
        self.assertNotEqual(data["result"]["id"], str(self.household_size.id))
        self.assertEqual(data["result"]["notes"], "New notes")
        self.household_size.refresh_from_db()
        self.assertFalse(self.household_size.is_active)
        self.assertEqual(self.household_size.notes, "Old notes")

    def test_correction_without_changes_keeps_active_value(self):
        self.force_login(create_user_with_role(USER_ROLE.ADMIN.name))
        response = self.query(self.mutation, input_data=self.base_input)
        content = json.loads(response.content)

        self.assertResponseNoErrors(response)
        data = content["data"]["createHouseholdSize"]
        self.assertTrue(data["ok"], content)
        self.assertEqual(data["result"]["id"], str(self.household_size.id))
        self.assertEqual(HouseholdSize.objects.filter(country=self.country).count(), 1)

    def test_correction_does_not_modify_figures(self):
        figure = FigureFactory.create(country=self.country, event=EventFactory.create(), household_size=3.0)
        self.force_login(create_user_with_role(USER_ROLE.ADMIN.name))
        response = self.query(self.mutation, input_data=self.input)
        content = json.loads(response.content)

        self.assertTrue(content["data"]["createHouseholdSize"]["ok"], content)
        figure.refresh_from_db()
        self.assertEqual(figure.household_size, 3.0)

    def test_invalid_household_size_correction_by_non_admin(self):
        for role in [USER_ROLE.REGIONAL_COORDINATOR, USER_ROLE.MONITORING_EXPERT, USER_ROLE.GUEST]:
            self.force_login(create_user_with_role(role.name))
            response = self.query(self.mutation, input_data=self.input)
            content = json.loads(response.content)
            self.assertIn(PERMISSION_DENIED_MESSAGE, content["errors"][0]["message"])

    def test_admin_cannot_delete_household_size(self):
        admin = create_user_with_role(USER_ROLE.ADMIN.name)
        self.assertFalse(admin.has_perm("country.delete_householdsize"))


class TestCarryOverHouseholdSize(HelixGraphQLTestCase):
    def setUp(self) -> None:
        self.country_a = CountryFactory.create()
        self.country_b = CountryFactory.create()
        self.mutation = """
        mutation CarryOverHouseholdSize {
            carryOverHouseholdSize {
                ok
                errors
                sourceYear
                targetYear
                totalCount
            }
        }
        """

    def carry_over(self) -> dict:
        response = self.query(self.mutation)
        self.assertResponseNoErrors(response)
        return json.loads(response.content)["data"]["carryOverHouseholdSize"]

    def test_carries_the_active_values_of_the_latest_year(self) -> None:
        HouseholdSizeFactory.create(country=self.country_a, year=2024, size=3.0, is_active=False)
        HouseholdSizeFactory.create(country=self.country_a, year=2024, size=4.0, is_active=True, notes="Census")
        # NOTE: A country without a value in the latest year gets no value
        HouseholdSizeFactory.create(country=self.country_b, year=2021, size=5.0, is_active=True)
        admin = create_user_with_role(USER_ROLE.ADMIN.name)
        self.force_login(admin)

        data = self.carry_over()

        self.assertTrue(data["ok"], data)
        self.assertEqual((data["sourceYear"], data["targetYear"], data["totalCount"]), (2024, 2025, 1))
        carried = HouseholdSize.objects.get(year=2025)
        self.assertEqual((carried.country, carried.size, carried.notes), (self.country_a, 4.0, "Census"))
        self.assertTrue(carried.is_active)
        self.assertEqual(carried.created_by, admin)

    def test_gap_filling_method_matches_import_command(self) -> None:
        for country, reference_date in [
            (self.country_a, "2024-06-30"),
            (self.country_b, "2026-01-01"),
        ]:
            HouseholdSizeFactory.create(country=country, year=2024, reference_date=reference_date, is_active=True)
        no_reference_country = CountryFactory.create()
        HouseholdSizeFactory.create(country=no_reference_country, year=2024, reference_date=None, is_active=True)
        self.force_login(create_user_with_role(USER_ROLE.ADMIN.name))

        data = self.carry_over()

        self.assertTrue(data["ok"], data)
        methods = dict(HouseholdSize.objects.filter(year=2025).values_list("country_id", "gap_filling_method"))
        self.assertEqual(
            methods,
            {
                self.country_a.id: HouseholdSize.GAP_FILLING_METHOD.FORWARD_FILLING,
                self.country_b.id: HouseholdSize.GAP_FILLING_METHOD.BACKWARD_FILLING,
                no_reference_country.id: None,
            },
        )

    def test_refuses_when_target_year_has_any_value(self) -> None:
        HouseholdSizeFactory.create(country=self.country_a, year=2024, is_active=True)
        HouseholdSizeFactory.create(country=self.country_b, year=2024, is_active=True)
        # NOTE: Even an archived value in the target year refuses the whole operation
        HouseholdSizeFactory.create(country=self.country_b, year=2025, is_active=False)
        self.force_login(create_user_with_role(USER_ROLE.ADMIN.name))

        data = self.carry_over()

        self.assertFalse(data["ok"], data)
        self.assertEqual(data["errors"][0]["field"], "nonFieldErrors")
        self.assertEqual(HouseholdSize.objects.filter(year=2025).count(), 1)

    def test_refuses_when_nothing_to_carry_over(self) -> None:
        HouseholdSizeFactory.create(country=self.country_a, year=2024, is_active=False)
        self.force_login(create_user_with_role(USER_ROLE.ADMIN.name))

        data = self.carry_over()

        self.assertFalse(data["ok"], data)
        self.assertFalse(HouseholdSize.objects.filter(year=2025).exists())

    def test_refuses_more_than_one_year_after_the_current_year(self) -> None:
        next_year = timezone.now().year + 1
        HouseholdSizeFactory.create(country=self.country_a, year=next_year, is_active=True)
        self.force_login(create_user_with_role(USER_ROLE.ADMIN.name))

        data = self.carry_over()

        self.assertFalse(data["ok"], data)
        self.assertFalse(HouseholdSize.objects.filter(year=next_year + 1).exists())

    def test_carry_over_by_non_admin(self) -> None:
        HouseholdSizeFactory.create(country=self.country_a, year=2024, is_active=True)
        for role in [USER_ROLE.MONITORING_EXPERT, USER_ROLE.REGIONAL_COORDINATOR, USER_ROLE.GUEST]:
            self.force_login(create_user_with_role(role.name))
            response = self.query(self.mutation)
            content = json.loads(response.content)
            self.assertIn(PERMISSION_DENIED_MESSAGE, content["errors"][0]["message"])
        self.assertFalse(HouseholdSize.objects.filter(year=2025).exists())


class TestEditPathsAgree(HelixGraphQLTestCase):
    """
    The same edit made in the application and by the update_ahhs command leaves the same household size rows.
    """

    YEAR = 2024
    FIELDS = ("year", "is_active", *HouseholdSize.DATA_FIELDS)

    def setUp(self) -> None:
        self.app_country = CountryFactory.create(iso3="IND")
        self.command_country = CountryFactory.create(iso3="NPL")
        for country in (self.app_country, self.command_country):
            HouseholdSizeFactory.create(
                country=country,
                year=self.YEAR,
                size=5.0,
                data_source_category="Census",
                source="Old source",
                source_link="https://example.com/old",
                notes="Old notes",
                reference_date=date(self.YEAR, 1, 1),
                gap_filling_method=HouseholdSize.GAP_FILLING_METHOD.EXACT_YEAR,
                is_active=True,
            )
        self.edit = {
            "size": 6.0,
            "data_source_category": "Survey",
            "source": "New source",
            "source_link": "https://example.com/new",
            "notes": "New notes",
            "reference_date": "2021-06-30",
        }

    def rows(self, country) -> list:
        return list(HouseholdSize.objects.filter(country=country).order_by("is_active").values(*self.FIELDS))

    def test_app_and_command_leave_the_same_rows(self):
        self.force_login(create_user_with_role(USER_ROLE.ADMIN.name))
        response = self.query(
            """
            mutation CreateHouseholdSize($input: HouseholdSizeCreateInputType!) {
                createHouseholdSize(data: $input) { ok errors }
            }
            """,
            input_data={
                "country": str(self.app_country.id),
                "year": self.YEAR,
                "size": self.edit["size"],
                "dataSourceCategory": self.edit["data_source_category"],
                "source": self.edit["source"],
                "sourceLink": self.edit["source_link"],
                "notes": self.edit["notes"],
                "referenceDate": self.edit["reference_date"],
            },
        )
        self.assertTrue(json.loads(response.content)["data"]["createHouseholdSize"]["ok"], response.content)

        with tempfile.NamedTemporaryFile(mode="w", suffix=".csv", delete=False) as csv_file:
            writer = csv.writer(csv_file)
            writer.writerow(
                ["Year", "AHHS", "ISO3", "Data source category", "Reference date", "Source", "Source link", "Notes"]
            )
            writer.writerow(
                [
                    self.YEAR,
                    self.edit["size"],
                    "NPL",
                    self.edit["data_source_category"],
                    self.edit["reference_date"],
                    self.edit["source"],
                    self.edit["source_link"],
                    self.edit["notes"],
                ]
            )
        call_command("update_ahhs", csv_file.name, year=self.YEAR, figure_update_mode="none", stdout=StringIO())

        self.assertEqual(len(self.rows(self.app_country)), 2)
        self.assertEqual(self.rows(self.app_country), self.rows(self.command_country))
