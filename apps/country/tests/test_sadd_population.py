"""Tests for the SaddPopulation model and saddUploadPopulation mutation.

Each acceptance criterion from U8.1 / A8.1.1 / A8.1.2 has its own test.
"""

import io
import json

from django.contrib.auth.models import Permission

from apps.country.models import SaddPopulation
from apps.users.enums import USER_ROLE
from utils.factories import CountryFactory, MonitoringSubRegionFactory
from utils.tests import HelixGraphQLTestCase, create_user_with_role

UPLOAD_MUTATION = """
    mutation SaddUploadPopulation($file: Upload!) {
      saddUploadPopulation(file: $file) {
        ok
        errors
      }
    }
"""

WPP_HEADER = (
    "SortOrder,LocID,Notes,ISO3_code,ISO2_code,SDMX_code,LocTypeID,LocTypeName,"
    "ParentID,Location,VarID,Variant,Time,MidPeriod,AgeGrp,AgeGrpStart,AgeGrpSpan,"
    "PopMale,PopFemale,PopTotal"
)


def _make_wpp_row(iso3, time, age_grp, pop_male, pop_female, pop_total, loc_type="Country/Area"):
    return (
        f"1,1,,{iso3},,,,{loc_type},,Country,1,Medium,{time},0.5,"
        f"{age_grp},0,1,{pop_male},{pop_female},{pop_total}"
    )


def _wpp_csv(*data_rows):
    """Build a minimal WPP CSV with the standard header."""
    return "\n".join([WPP_HEADER] + list(data_rows))


def _representative_rows(iso3, time, pop_male="10.0", pop_female="9.0", pop_total="19.0"):
    """One representative age per band — enough to populate all five groups."""
    return [_make_wpp_row(iso3, time, str(age), pop_male, pop_female, pop_total) for age in [0, 5, 12, 18, 60]]


def _upload_csv(client, csv_content):
    """POST the mutation with csv_content as the uploaded file."""
    file_bytes = csv_content.encode("utf-8")
    operations = json.dumps({"query": UPLOAD_MUTATION, "variables": {"file": None}})
    file_map = json.dumps({"f0": ["variables.file"]})
    return client.post(
        "/graphql",
        data={
            "operations": operations,
            "map": file_map,
            "f0": io.BytesIO(file_bytes),
        },
    )


class TestSaddUploadPopulation(HelixGraphQLTestCase):
    def setUp(self):
        super().setUp()
        self.admin = create_user_with_role(
            USER_ROLE.ADMIN.name,
            monitoring_sub_region=MonitoringSubRegionFactory.create().id,
        )
        perm = Permission.objects.get(codename="upload_sadd_population")
        self.admin.user_permissions.add(perm)

        self.country = CountryFactory.create()
        self.country.iso3 = "TST"
        self.country.save()

    def _upload(self, *data_rows):
        """Upload a WPP CSV built from the given data rows as the admin user."""
        return _upload_csv(self._client, _wpp_csv(*data_rows))

    # ------------------------------------------------------------------
    # Authentication / permission
    # ------------------------------------------------------------------

    def test_requires_authentication(self):
        resp = _upload_csv(self._client, _wpp_csv())
        self.assertIsNone(resp.json()["data"]["saddUploadPopulation"])

    def test_requires_upload_permission(self):
        no_perm_user = create_user_with_role(USER_ROLE.ADMIN.name)
        self.force_login(no_perm_user)
        resp = _upload_csv(self._client, _wpp_csv())
        self.assertIsNone(resp.json()["data"]["saddUploadPopulation"])

    # ------------------------------------------------------------------
    # File validation — invalid files are rejected with per-row errors
    # and nothing is written
    # ------------------------------------------------------------------

    def test_missing_required_column_is_rejected(self):
        # Drop AgeGrp from the header.
        bad_header = WPP_HEADER.replace(",AgeGrp", "")
        self.force_login(self.admin)
        resp = _upload_csv(self._client, f"{bad_header}\n")
        content = resp.json()["data"]["saddUploadPopulation"]
        self.assertFalse(content["ok"])
        self.assertIn("AgeGrp", json.dumps(content["errors"]))

    def test_invalid_time_value_is_reported(self):
        self.force_login(self.admin)
        row = _make_wpp_row("TST", "not-a-year", "0", "1.0", "1.0", "2.0")
        content = self._upload(row)["data"]["saddUploadPopulation"]
        self.assertFalse(content["ok"])
        self.assertGreater(len(content["errors"] or []), 0)

    def test_invalid_age_group_is_reported(self):
        self.force_login(self.admin)
        row = _make_wpp_row("TST", "2024", "999", "1.0", "1.0", "2.0")
        content = self._upload(row)["data"]["saddUploadPopulation"]
        self.assertFalse(content["ok"])
        self.assertIn("AgeGrp", json.dumps(content["errors"]))

    def test_invalid_population_value_is_reported(self):
        self.force_login(self.admin)
        row = _make_wpp_row("TST", "2024", "0", "not-a-number", "1.0", "2.0")
        content = self._upload(row)["data"]["saddUploadPopulation"]
        self.assertFalse(content["ok"])
        self.assertIn("PopMale", json.dumps(content["errors"]))

    def test_all_errors_are_reported_before_first_write(self):
        """An invalid file is rejected with per-row errors; nothing is written at all."""
        self.force_login(self.admin)
        row1 = _make_wpp_row("TST", "bad-year", "0", "1.0", "1.0", "2.0")
        row2 = _make_wpp_row("TST", "2024", "0", "also-bad", "1.0", "2.0")
        content = self._upload(row1, row2)["data"]["saddUploadPopulation"]
        self.assertFalse(content["ok"])
        # Both errors must be present (not just the first one).
        self.assertGreaterEqual(len(content["errors"] or []), 2)
        self.assertEqual(SaddPopulation.objects.count(), 0)

    # ------------------------------------------------------------------
    # Successful import
    # ------------------------------------------------------------------

    def test_new_rows_are_created(self):
        self.force_login(self.admin)
        rows = _representative_rows("TST", "2024")
        content = self._upload(*rows)["data"]["saddUploadPopulation"]
        self.assertTrue(content["ok"], content)
        # Three sex values (MALE / FEMALE / BOTH) for one country-year → 3 active rows.
        self.assertEqual(SaddPopulation.objects.filter(is_active=True).count(), 3)

    def test_non_country_rows_are_skipped(self):
        """LocTypeName != 'Country/Area' rows must be silently ignored."""
        self.force_login(self.admin)
        row = _make_wpp_row("TST", "2024", "0", "10.0", "9.0", "19.0", loc_type="Region")
        content = self._upload(row)["data"]["saddUploadPopulation"]
        self.assertTrue(content["ok"], content)
        self.assertEqual(SaddPopulation.objects.count(), 0)

    def test_unknown_iso3_is_silently_skipped(self):
        """WPP codes not present in Helix's Country table must not cause errors."""
        self.force_login(self.admin)
        rows = _representative_rows("ZZZ", "2024")
        content = self._upload(*rows)["data"]["saddUploadPopulation"]
        self.assertTrue(content["ok"], content)
        self.assertEqual(SaddPopulation.objects.count(), 0)

    def test_year_is_shifted_back_by_one(self):
        """WPP Time=2024 (1 Jan) must be stored as year=2023 (end-of-year stock)."""
        self.force_login(self.admin)
        self._upload(*_representative_rows("TST", "2024"))
        self.assertTrue(SaddPopulation.objects.filter(year=2023).exists())
        self.assertFalse(SaddPopulation.objects.filter(year=2024).exists())

    def test_populations_converted_from_thousands_to_integer_counts(self):
        """WPP thousands (10.5) must be stored as integer people (10500)."""
        self.force_login(self.admin)
        # Age-0 row: PopMale=10.5 → stored zero_to_four=10500 for MALE row.
        rows = [_make_wpp_row("TST", "2024", str(age), "10.5", "9.5", "20.0") for age in [0, 5, 12, 18, 60]]
        content = self._upload(*rows)["data"]["saddUploadPopulation"]
        self.assertTrue(content["ok"], content)
        male_row = SaddPopulation.objects.get(year=2023, sex=SaddPopulation.Sex.MALE)
        self.assertEqual(male_row.zero_to_four, 10500)

    def test_single_ages_are_summed_into_bands(self):
        """Multiple single-year ages in the same band must accumulate."""
        self.force_login(self.admin)
        # Ages 0 and 1 both fall in zero_to_four; each contributes PopMale=5.0 (thousands).
        rows = [
            _make_wpp_row("TST", "2024", "0", "5.0", "4.0", "9.0"),
            _make_wpp_row("TST", "2024", "1", "5.0", "4.0", "9.0"),
            # fill remaining bands
            *[_make_wpp_row("TST", "2024", str(age), "0.0", "0.0", "0.0") for age in [5, 12, 18, 60]],
        ]
        self._upload(*rows)
        male_row = SaddPopulation.objects.get(year=2023, sex=SaddPopulation.Sex.MALE)
        # 5.0 + 5.0 = 10.0 thousands → 10,000 people
        self.assertEqual(male_row.zero_to_four, 10000)

    # ------------------------------------------------------------------
    # Archive-on-edit semantics
    # ------------------------------------------------------------------

    def test_unchanged_row_is_left_alone(self):
        """Re-uploading the same values must not create or archive any rows."""
        self.force_login(self.admin)
        rows = _representative_rows("TST", "2024")
        self._upload(*rows)
        ids_after_first = set(SaddPopulation.objects.values_list("id", flat=True))

        self._upload(*rows)
        ids_after_second = set(SaddPopulation.objects.values_list("id", flat=True))

        self.assertEqual(ids_after_first, ids_after_second)

    def test_changed_row_archives_old_and_inserts_new(self):
        """An upload with different values must deactivate the old row and add a new one."""
        self.force_login(self.admin)
        self._upload(*_representative_rows("TST", "2024"))
        old_active_ids = set(SaddPopulation.objects.filter(is_active=True).values_list("id", flat=True))
        total_before = SaddPopulation.objects.count()

        # Upload with doubled population.
        self._upload(*_representative_rows("TST", "2024", pop_male="20.0", pop_female="18.0", pop_total="38.0"))

        # Old rows are archived; new active rows are present.
        self.assertEqual(SaddPopulation.objects.filter(is_active=True).count(), 3)
        self.assertEqual(SaddPopulation.objects.filter(is_active=False).count(), 3)
        self.assertEqual(SaddPopulation.objects.count(), total_before + 3)

        new_active_ids = set(SaddPopulation.objects.filter(is_active=True).values_list("id", flat=True))
        self.assertTrue(old_active_ids.isdisjoint(new_active_ids))

    def test_archived_row_records_who_changed_it(self):
        """The uploading user must be set as last_modified_by on archived rows."""
        self.force_login(self.admin)
        self._upload(*_representative_rows("TST", "2024"))
        self._upload(*_representative_rows("TST", "2024", pop_male="20.0", pop_female="18.0", pop_total="38.0"))

        archived = SaddPopulation.objects.filter(is_active=False).first()
        self.assertIsNotNone(archived.last_modified_by)
        self.assertEqual(archived.last_modified_by_id, self.admin.id)

    def test_superseded_rows_remain_retrievable(self):
        """Archived rows must still be in the database, not deleted."""
        self.force_login(self.admin)
        self._upload(*_representative_rows("TST", "2024"))
        self._upload(*_representative_rows("TST", "2024", pop_male="20.0", pop_female="18.0", pop_total="38.0"))
        # Both versions exist: 3 archived + 3 active.
        self.assertEqual(SaddPopulation.objects.count(), 6)
        self.assertGreater(SaddPopulation.objects.filter(is_active=False).count(), 0)

    def test_at_most_one_active_row_per_country_year_sex(self):
        """After repeated uploads, each (country, year, sex) tuple has at most one active row."""
        self.force_login(self.admin)
        for multiplier in ["1.0", "2.0", "3.0"]:
            rows = [
                _make_wpp_row("TST", "2024", str(age), multiplier, multiplier, multiplier)
                for age in [0, 5, 12, 18, 60]
            ]
            self._upload(*rows)

        for sex in (SaddPopulation.Sex.BOTH, SaddPopulation.Sex.FEMALE, SaddPopulation.Sex.MALE):
            active_count = SaddPopulation.objects.filter(
                country=self.country, year=2023, sex=sex, is_active=True
            ).count()
            self.assertLessEqual(active_count, 1, f"More than one active row for sex={sex}")
