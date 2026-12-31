"""Tests for the SaddPopulation model and saddUploadPopulation mutation.

The upload is synchronous (foreground): the client splits the full WPP dataset into
smaller year-range chunks and uploads each one, which the mutation parses and applies
in-request. Validation is file-level only — a structurally-invalid file is rejected
outright with no per-row error reporting.
"""

import io
import json

from django.test import override_settings

from apps.contrib.models import ExcelDownload
from apps.country.enums import HouseholdSizeStatusEnum
from apps.country.models import SaddPopulation
from apps.users.enums import USER_ROLE
from utils.factories import CountryFactory, MonitoringSubRegionFactory, UserFactory
from utils.tests import HelixGraphQLTestCase, create_user_with_role

UPLOAD_MUTATION = """
    mutation SaddUploadPopulation($file: Upload!, $allowDelete: Boolean) {
      saddUploadPopulation(file: $file, allowDelete: $allowDelete) {
        ok
        errors
        createdCount
        updatedCount
        deletedCount
        unchangedCount
        missingCountryCount
        missingYears
      }
    }
"""

WPP_HEADER = (
    "SortOrder,LocID,Notes,ISO3_code,ISO2_code,SDMX_code,LocTypeID,LocTypeName,"
    "ParentID,Location,VarID,Variant,Time,MidPeriod,AgeGrp,AgeGrpStart,AgeGrpSpan,"
    "PopMale,PopFemale,PopTotal"
)


def _make_wpp_row(
    iso3, time, age_grp, pop_male, pop_female, pop_total, loc_type="Country/Area", variant="Medium", mid_period=None
):
    return (
        f"1,1,,{iso3},,,,{loc_type},,Country,1,{variant},{time},{mid_period or time},"
        f"{age_grp},0,1,{pop_male},{pop_female},{pop_total}"
    )


def _wpp_csv(*data_rows, fill_ages=True):
    """Build a WPP CSV. The ages that the given rows leave out are added with no population."""
    rows = list(data_rows)
    if fill_ages:
        columns = WPP_HEADER.split(",")
        iso3, time, age, loc_type = (columns.index(name) for name in ("ISO3_code", "Time", "AgeGrp", "LocTypeName"))
        cells = [row.split(",") for row in data_rows]
        given = {(row[iso3], row[time], row[age], row[loc_type]) for row in cells if len(row) == len(columns)}
        for country, year, location in sorted({(key[0], key[1], key[3]) for key in given}):
            for age_group in [*map(str, range(100)), "100+"]:
                if (country, year, age_group, location) not in given:
                    rows.append(_make_wpp_row(country, year, age_group, 0, 0, 0, loc_type=location))
    return "\n".join([WPP_HEADER] + rows)


def _representative_rows(iso3, time, pop_male="10.0", pop_female="9.0", pop_total="19.0"):
    """One representative age per band — enough to populate all five groups."""
    return [_make_wpp_row(iso3, time, str(age), pop_male, pop_female, pop_total) for age in [0, 5, 12, 18, 60]]


def _upload_bytes(client, file_bytes, filename="upload.csv", allow_delete=False):
    """POST the mutation with raw bytes as the uploaded file (processed in-request).

    filename drives the server-side extension check; defaults to a .csv name so the
    happy-path helpers reach the parser.
    """
    upload = io.BytesIO(file_bytes)
    upload.name = filename
    operations = json.dumps({"query": UPLOAD_MUTATION, "variables": {"file": None, "allowDelete": allow_delete}})
    file_map = json.dumps({"f0": ["variables.file"]})
    return client.post(
        "/graphql",
        data={
            "operations": operations,
            "map": file_map,
            "f0": upload,
        },
    )


def _upload_csv(client, csv_content, **kwargs):
    """POST the mutation with csv_content as the uploaded file (processed in-request)."""
    return _upload_bytes(client, csv_content.encode("utf-8"), **kwargs)


class TestSaddUploadPopulation(HelixGraphQLTestCase):
    def setUp(self):
        super().setUp()
        # The ADMIN role carries the upload_sadd_population permission (see roles.py),
        # so no direct user_permissions grant is needed.
        self.admin = create_user_with_role(
            USER_ROLE.ADMIN.name,
            monitoring_sub_region=MonitoringSubRegionFactory.create().id,
        )

        self.country = CountryFactory.create()
        self.country.iso3 = "TST"
        self.country.save()

    def _upload(self, *data_rows, **kwargs):
        """Upload a WPP CSV built from the given data rows as the admin user.

        Returns the parsed JSON body so callers can index ["data"] directly.
        """
        return _upload_csv(self._client, _wpp_csv(*data_rows), **kwargs).json()

    # ------------------------------------------------------------------
    # Authentication / permission
    # ------------------------------------------------------------------

    def test_requires_authentication(self):
        resp = _upload_csv(self._client, _wpp_csv())
        self.assertIsNone(resp.json()["data"]["saddUploadPopulation"])

    def test_non_admin_role_is_denied(self):
        """A privileged but non-admin role (Monitoring Expert) lacks the permission."""
        monitoring_expert = create_user_with_role(USER_ROLE.MONITORING_EXPERT.name)
        self.force_login(monitoring_expert)
        resp = _upload_csv(self._client, _wpp_csv())
        self.assertIsNone(resp.json()["data"]["saddUploadPopulation"])

    def test_superuser_is_granted_upload_permission(self):
        """A superuser passes has_perms via Django's ModelBackend even without any role."""
        superuser = UserFactory.create(is_superuser=True)
        self.force_login(superuser)
        resp = _upload_csv(self._client, _wpp_csv(*_representative_rows("TST", "2024")))
        self.assertTrue(resp.json()["data"]["saddUploadPopulation"]["ok"])

    # ------------------------------------------------------------------
    # File-level validation — an invalid file is rejected outright and
    # nothing is written; there is no per-row error reporting.
    # ------------------------------------------------------------------

    def test_missing_required_column_is_rejected(self):
        # Drop AgeGrp from the header.
        bad_header = WPP_HEADER.replace(",AgeGrp", "")
        self.force_login(self.admin)
        resp = _upload_csv(self._client, f"{bad_header}\n")
        content = resp.json()["data"]["saddUploadPopulation"]
        self.assertFalse(content["ok"])
        self.assertIn("AgeGrp", json.dumps(content["errors"]))

    def test_non_numeric_time_rejects_whole_file(self):
        self.force_login(self.admin)
        # A single unparseable value invalidates the file; nothing is written.
        rows = [_make_wpp_row("TST", "not-a-year", "0", "1.0", "1.0", "2.0")]
        content = self._upload(*rows)["data"]["saddUploadPopulation"]
        self.assertFalse(content["ok"])
        self.assertIn("file", json.dumps(content["errors"]))
        self.assertEqual(SaddPopulation.objects.count(), 0)

    def test_non_numeric_population_rejects_whole_file(self):
        self.force_login(self.admin)
        # Mix a valid row with one bad population value — the whole file is rejected.
        rows = [
            _make_wpp_row("TST", "2024", "0", "10.0", "9.0", "19.0"),
            _make_wpp_row("TST", "2024", "5", "not-a-number", "9.0", "19.0"),
        ]
        content = self._upload(*rows)["data"]["saddUploadPopulation"]
        self.assertFalse(content["ok"])
        self.assertEqual(SaddPopulation.objects.count(), 0)

    def test_non_csv_extension_is_rejected(self):
        """A file whose name is not .csv (e.g. a .pdf) is rejected up front as invalid."""
        self.force_login(self.admin)
        content = _upload_bytes(self._client, b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n", filename="document.pdf").json()["data"][
            "saddUploadPopulation"
        ]
        self.assertFalse(content["ok"])
        self.assertIn("not a CSV file", json.dumps(content["errors"]))
        self.assertEqual(SaddPopulation.objects.count(), 0)

    def test_binary_file_renamed_to_csv_is_rejected_cleanly(self):
        """A binary file renamed to .csv (e.g. an .xlsx) must fail validation, not crash.

        The .csv name slips past the extension check; the UTF-8 decode in the parser then
        catches it. An .xlsx is a ZIP archive (magic bytes PK\\x03\\x04) — not valid UTF-8.
        """
        import io as _io
        import zipfile

        buf = _io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("xl/worksheets/sheet1.xml", "<sheetData><row><c><v>1</v></c></row></sheetData>" * 50)
        self.force_login(self.admin)
        content = _upload_bytes(self._client, buf.getvalue(), filename="data.csv").json()["data"]["saddUploadPopulation"]
        self.assertFalse(content["ok"])
        self.assertIn("UTF-8", json.dumps(content["errors"]))
        self.assertEqual(SaddPopulation.objects.count(), 0)

    def test_non_utf8_text_file_is_rejected_cleanly(self):
        """A CSV saved in a non-UTF-8 encoding (e.g. Latin-1) must be rejected, not crash."""
        # 0xe9 is 'é' in Latin-1 but an invalid UTF-8 start byte.
        file_bytes = (WPP_HEADER + "\n").encode("utf-8") + b"1,1,,caf\xe9,\n"
        self.force_login(self.admin)
        content = _upload_bytes(self._client, file_bytes).json()["data"]["saddUploadPopulation"]
        self.assertFalse(content["ok"])
        self.assertIn("UTF-8", json.dumps(content["errors"]))
        self.assertEqual(SaddPopulation.objects.count(), 0)

    def test_invalid_rows_reject_the_whole_file(self):
        self.force_login(self.admin)
        valid = _representative_rows("TST", "2024")
        invalid = {
            "repeated": valid[0],
            "negative": _make_wpp_row("TST", "2024", "1", "-1.0", "1.0", "0.0"),
            "not a number": _make_wpp_row("TST", "2024", "1", "nan", "1.0", "1.0"),
            "infinite": _make_wpp_row("TST", "2024", "1", "1.0", "1.0", "inf"),
            "too large": _make_wpp_row("TST", "2024", "1", "1.0", "1.0", "2147484"),
            "age above 100": _make_wpp_row("TST", "2024", "101", "1.0", "1.0", "2.0"),
            "negative age": _make_wpp_row("TST", "2024", "-1", "1.0", "1.0", "2.0"),
            "other variant": _make_wpp_row("TST", "2024", "1", "1.0", "1.0", "2.0", variant="High"),
            "mid-year": _make_wpp_row("TST", "2024", "1", "1.0", "1.0", "2.0", mid_period="2024.5"),
            "cut off": "1,1,,TST",
            "open quote": '1,1,"',
        }
        for name, row in invalid.items():
            with self.subTest(name):
                content = self._upload(*valid, row)["data"]["saddUploadPopulation"]
                self.assertFalse(content["ok"])
                self.assertIn("WPP2024_Population1JanuaryBySingleAgeSex_Medium", content["errors"][0]["messages"])
                self.assertEqual(SaddPopulation.objects.count(), 0)

    def test_nul_bytes_are_rejected_cleanly(self):
        self.force_login(self.admin)
        content = _upload_bytes(self._client, f"{WPP_HEADER}\n\0\n".encode()).json()["data"]["saddUploadPopulation"]
        self.assertFalse(content["ok"])

    def test_file_without_a_helix_country_is_rejected(self):
        self.force_login(self.admin)
        for rows in ([], _representative_rows("ZZZ", "2024")):
            content = self._upload(*rows)["data"]["saddUploadPopulation"]
            self.assertFalse(content["ok"])
            self.assertIn("no countries that are in Helix", content["errors"][0]["messages"])

    @override_settings(SADD_WPP_MAX_FILE_SIZE=100)
    def test_file_above_the_size_limit_is_rejected(self):
        self.force_login(self.admin)
        content = self._upload(*_representative_rows("TST", "2024"))["data"]["saddUploadPopulation"]
        self.assertFalse(content["ok"])
        self.assertIn("too large", content["errors"][0]["messages"])
        self.assertEqual(SaddPopulation.objects.count(), 0)

    # ------------------------------------------------------------------
    # Successful import
    # ------------------------------------------------------------------

    def test_every_single_age_is_summed_for_each_sex(self):
        """A byte order mark and a lower-case ISO3 are accepted."""
        self.force_login(self.admin)
        rows = [_make_wpp_row("tst", "2024", "100+" if age == 100 else age, age, 1000, age + 1000) for age in range(101)]
        file = _wpp_csv(*rows).replace("SortOrder,LocID,Notes,ISO3_code", "ISO3_code,LocID,Notes,SortOrder", 1)
        file = "\n".join([file.split("\n")[0]] + [row.replace("1,1,,tst", "tst,1,,1", 1) for row in rows])
        content = _upload_bytes(self._client, file.encode("utf-8-sig")).json()["data"]["saddUploadPopulation"]
        self.assertTrue(content["ok"], content)

        ages = [range(0, 5), range(5, 12), range(12, 18), range(18, 60), range(60, 101)]
        male = [sum(band) * 1000 for band in ages]
        female = [len(band) * 1000 * 1000 for band in ages]
        stored = {
            row.sex: ([getattr(row, field) for field in SaddPopulation.AGE_BAND_FIELDS], row.created_by)
            for row in SaddPopulation.objects.all()
        }
        self.assertEqual(
            stored,
            {
                SaddPopulation.Sex.MALE: (male, self.admin),
                SaddPopulation.Sex.FEMALE: (female, self.admin),
                SaddPopulation.Sex.BOTH: ([m + f for m, f in zip(male, female)], self.admin),
            },
        )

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
        row = _make_wpp_row("TST", "2025", "0", "10.0", "9.0", "19.0", loc_type="Region")
        content = self._upload(row, *_representative_rows("TST", "2024"))["data"]["saddUploadPopulation"]
        self.assertTrue(content["ok"], content)
        self.assertEqual(set(SaddPopulation.objects.values_list("year", flat=True)), {2023})

    def test_unknown_iso3_is_silently_skipped(self):
        """WPP codes not present in Helix's Country table must not cause errors."""
        self.force_login(self.admin)
        rows = _representative_rows("ZZZ", "2024") + _representative_rows("TST", "2024")
        content = self._upload(*rows)["data"]["saddUploadPopulation"]
        self.assertTrue(content["ok"], content)
        self.assertEqual(set(SaddPopulation.objects.values_list("country", flat=True)), {self.country.id})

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

    def test_a_missing_age_rejects_the_whole_file(self):
        self.force_login(self.admin)
        rows = _wpp_csv(*_representative_rows("TST", "2024")).splitlines()[1:]
        rows.remove(next(row for row in rows if ",100+," in row))

        content = _upload_csv(self._client, _wpp_csv(*rows, fill_ages=False)).json()["data"]["saddUploadPopulation"]

        self.assertFalse(content["ok"])
        self.assertIn("ages are missing for TST in 2024", content["errors"][0]["messages"])
        self.assertFalse(SaddPopulation.objects.exists())

    def test_counts_rows_by_change(self):
        self.force_login(self.admin)

        def counts(*rows):
            content = self._upload(*rows)["data"]["saddUploadPopulation"]
            return content["createdCount"], content["updatedCount"], content["deletedCount"], content["unchangedCount"]

        rows = _representative_rows("TST", "2024")
        self.assertEqual(counts(*rows), (3, 0, 0, 0))
        self.assertEqual(counts(*rows), (0, 0, 0, 3))
        # The male population of 2024 changes, and 2025 is new.
        changed = _representative_rows("TST", "2024", pop_male="20.0") + _representative_rows("TST", "2025")
        self.assertEqual(counts(*changed), (3, 1, 0, 2))

    def test_a_country_missing_from_the_file_is_archived_for_the_years_in_the_file(self):
        self.force_login(self.admin)
        other = CountryFactory.create(iso3="OTH")
        self._upload(
            *[row for iso3 in ("TST", "OTH") for year in ("2024", "2025") for row in _representative_rows(iso3, year)]
        )

        # The male population of TST changes too, but nothing is saved without the permission to delete.
        rows = _representative_rows("TST", "2024", pop_male="20.0")
        content = self._upload(*rows)["data"]["saddUploadPopulation"]
        self.assertEqual((content["ok"], content["missingCountryCount"], content["missingYears"]), (False, 1, [2023]))
        self.assertFalse(SaddPopulation.objects.filter(is_active=False).exists())

        content = self._upload(*rows, allow_delete=True)["data"]["saddUploadPopulation"]
        self.assertTrue(content["ok"])
        self.assertEqual((content["updatedCount"], content["deletedCount"], content["unchangedCount"]), (1, 3, 2))
        archived = SaddPopulation.objects.filter(is_active=False, country=other)
        self.assertEqual(set(archived.values_list("country", "year", "last_modified_by")), {(other.id, 2023, self.admin.id)})
        self.assertEqual(SaddPopulation.objects.filter(is_active=True).count(), 9)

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

    def test_other_years_stay_active(self):
        self.force_login(self.admin)
        self._upload(*_representative_rows("TST", "2023"))
        self._upload(*_representative_rows("TST", "2024"))
        self._upload(*_representative_rows("TST", "2024", pop_male="20.0"))
        self.assertEqual(SaddPopulation.objects.filter(is_active=True, year=2022).count(), 3)
        self.assertEqual(SaddPopulation.objects.filter(is_active=True, year=2023).count(), 3)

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
            rows = [_make_wpp_row("TST", "2024", str(age), multiplier, multiplier, multiplier) for age in [0, 5, 12, 18, 60]]
            self._upload(*rows)

        for sex in (SaddPopulation.Sex.BOTH, SaddPopulation.Sex.FEMALE, SaddPopulation.Sex.MALE):
            active_count = SaddPopulation.objects.filter(country=self.country, year=2023, sex=sex, is_active=True).count()
            self.assertLessEqual(active_count, 1, f"More than one active row for sex={sex}")


TOTAL_QUERY = """
    query SaddPopulationList {
      saddPopulationList(filters: { status: ALL }) {
        results {
          id
          zeroToFour
          fiveToEleven
          twelveToSeventeen
          eighteenToFiftynine
          sixtyPlus
          total
        }
      }
    }
"""


class TestSaddPopulationTotalField(HelixGraphQLTestCase):
    """The read-only `total` field is the sum of the five age bands."""

    def setUp(self):
        super().setUp()
        self.user = create_user_with_role(
            USER_ROLE.ADMIN.name,
            monitoring_sub_region=MonitoringSubRegionFactory.create().id,
        )
        self.country = CountryFactory.create()

    def test_total_property_is_sum_of_age_bands(self):
        row = SaddPopulation(
            zero_to_four=10,
            five_to_eleven=20,
            twelve_to_seventeen=30,
            eighteen_to_fiftynine=40,
            sixty_plus=50,
        )
        self.assertEqual(row.total, 150)

    def test_total_is_exposed_on_the_query(self):
        SaddPopulation.objects.create(
            country=self.country,
            year=2023,
            sex=SaddPopulation.Sex.BOTH,
            created_by=self.user,
            zero_to_four=1,
            five_to_eleven=2,
            twelve_to_seventeen=3,
            eighteen_to_fiftynine=4,
            sixty_plus=5,
        )
        self.force_login(self.user)
        resp = self._client.post(
            "/graphql",
            data=json.dumps({"query": TOTAL_QUERY}),
            content_type="application/json",
        )
        results = resp.json()["data"]["saddPopulationList"]["results"]
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["total"], 15)


LIST_QUERY = """
    query SaddPopulationList($status: HouseholdSizeStatusEnum) {
      saddPopulationList(filters: { status: $status }) {
        results {
          id
          isActive
        }
      }
    }
"""


class TestSaddPopulationStatusFilter(HelixGraphQLTestCase):
    """The history view toggles active / archived / all, defaulting to active."""

    def setUp(self):
        super().setUp()
        self.admin = create_user_with_role(
            USER_ROLE.ADMIN.name,
            monitoring_sub_region=MonitoringSubRegionFactory.create().id,
        )

        self.country = CountryFactory.create()
        self.country.iso3 = "TST"
        self.country.save()

        # First upload creates 3 active rows; the second changes the values, which
        # archives those 3 and inserts 3 new active rows → 3 archived + 3 active.
        self.force_login(self.admin)
        _upload_csv(self._client, _wpp_csv(*_representative_rows("TST", "2024")))
        _upload_csv(
            self._client,
            _wpp_csv(*_representative_rows("TST", "2024", pop_male="20.0", pop_female="18.0", pop_total="38.0")),
        )
        assert SaddPopulation.objects.filter(is_active=True).count() == 3
        assert SaddPopulation.objects.filter(is_active=False).count() == 3

    def _list(self, status=None):
        resp = self._client.post(
            "/graphql",
            data=json.dumps({"query": LIST_QUERY, "variables": {"status": status}}),
            content_type="application/json",
        )
        return resp.json()["data"]["saddPopulationList"]["results"]

    def test_defaults_to_active_when_status_omitted(self):
        results = self._list()
        self.assertEqual(len(results), 3)
        self.assertTrue(all(r["isActive"] for r in results))

    def test_active_returns_only_active_rows(self):
        results = self._list("ACTIVE")
        self.assertEqual(len(results), 3)
        self.assertTrue(all(r["isActive"] for r in results))

    def test_archived_returns_only_archived_rows(self):
        results = self._list("ARCHIVED")
        self.assertEqual(len(results), 3)
        self.assertFalse(any(r["isActive"] for r in results))

    def test_all_returns_active_and_archived_rows(self):
        results = self._list("ALL")
        self.assertEqual(len(results), 6)


EXPORT_MUTATION = """
    mutation ExportSaddPopulation($filters: SaddPopulationFilterDataInputType!) {
      exportSaddPopulation(filters: $filters) {
        ok
        errors
        result {
          id
        }
      }
    }
"""


class TestSaddPopulationExport(HelixGraphQLTestCase):
    """The export mutation enqueues an Excel download; get_excel_sheets_data builds its rows."""

    def setUp(self):
        super().setUp()
        self.admin = create_user_with_role(
            USER_ROLE.ADMIN.name,
            monitoring_sub_region=MonitoringSubRegionFactory.create().id,
        )

        self.country = CountryFactory.create()
        self.country.iso3 = "TST"
        self.country.save()

        # Two uploads → 3 archived + 3 active rows for (TST, 2023).
        self.force_login(self.admin)
        _upload_csv(self._client, _wpp_csv(*_representative_rows("TST", "2024")))
        _upload_csv(
            self._client,
            _wpp_csv(*_representative_rows("TST", "2024", pop_male="20.0", pop_female="18.0", pop_total="38.0")),
        )

    def _export(self, **filters):
        resp = self._client.post(
            "/graphql",
            data=json.dumps({"query": EXPORT_MUTATION, "variables": {"filters": filters}}),
            content_type="application/json",
        )
        return resp.json()["data"]["exportSaddPopulation"]

    # ------------------------------------------------------------------
    # Mutation — enqueues an ExcelDownload of the right type
    # ------------------------------------------------------------------

    def test_export_enqueues_download(self):
        content = self._export(status="ALL")
        self.assertTrue(content["ok"], content)
        self.assertIsNotNone(content["result"]["id"])

        download = ExcelDownload.objects.get(id=content["result"]["id"])
        self.assertEqual(download.download_type, ExcelDownload.DOWNLOAD_TYPES.SADD_POPULATION.value)
        self.assertEqual(download.created_by_id, self.admin.id)
        # The status enum is persisted by its value; get_excel_sheets_data relies on this.
        self.assertEqual(download.filters, {"status": HouseholdSizeStatusEnum.ALL.value})

    # ------------------------------------------------------------------
    # get_excel_sheets_data — the rows that end up in the workbook
    # ------------------------------------------------------------------

    def test_sheet_data_defaults_to_active_rows(self):
        sheet = SaddPopulation.get_excel_sheets_data(user_id=self.admin.id, filters={})
        self.assertEqual(len(list(sheet["data"])), 3)

    def test_sheet_data_respects_status_filter(self):
        sheet = SaddPopulation.get_excel_sheets_data(
            user_id=self.admin.id, filters={"status": HouseholdSizeStatusEnum.ALL.value}
        )
        self.assertEqual(len(list(sheet["data"])), 6)

    def test_sheet_data_has_expected_headers(self):
        sheet = SaddPopulation.get_excel_sheets_data(user_id=self.admin.id, filters={})
        self.assertEqual(
            list(sheet["headers"].keys()),
            [
                "country__iso3",
                "country__region__name",
                "country__idmc_short_name",
                "year",
                "sex",
                "is_active",
                "zero_to_four",
                "five_to_eleven",
                "twelve_to_seventeen",
                "eighteen_to_fiftynine",
                "sixty_plus",
            ],
        )

    def test_sheet_data_transformer_renders_sex_label(self):
        sheet = SaddPopulation.get_excel_sheets_data(
            user_id=self.admin.id, filters={"status": HouseholdSizeStatusEnum.ALL.value}
        )
        labels = {sheet["transformer"](datum)["sex"] for datum in sheet["data"]}
        self.assertEqual(labels, {"Both", "Female", "Male"})
