"""saveGiddReleaseRevisions (A10.1.3) and the revision note on updateGiddRelease.

One mutation takes a release's whole revision table as an .xlsx sheet. Every row is validated before
anything is written, then the release's rows are replaced (delete all, bulk create). The release permission and
the metadata edit rule apply: any draft and the LIVE release are open at any time, any other
published release is refused. An allowed save records who made it on the release.
"""

import io
import json
import re
import tempfile
import zipfile

from django.core.management import CommandError, call_command
from django.utils import timezone
from openpyxl import Workbook, load_workbook
from openpyxl.chart import BarChart

from apps.crisis.models import Crisis
from apps.entry.models import Figure
from apps.gidd.models import GiddRelease, GiddReleaseRevision, StatusLog
from apps.gidd.revision_import import MAX_ROWS
from apps.gidd.serializers import RELEASE_TEXT_MAX_LENGTH
from apps.gidd.tests.test_gidd_release_mutations import make_release
from apps.gidd.tests.test_release_edit_window import make_live, make_log
from apps.users.enums import USER_ROLE
from utils.factories import CountryFactory, MonitoringSubRegionFactory
from utils.tests import HelixGraphQLTestCase, create_user_with_role

SAVE_MUTATION = """
    mutation SaveRevisions($releaseId: ID!, $file: Upload!, $revisionNote: String) {
      saveGiddReleaseRevisions(releaseId: $releaseId, file: $file, revisionNote: $revisionNote) {
        ok
        errors
        result { id year cause category country { id } release { id } }
        deletedResult { id }
      }
    }
"""

RELEASE_UPDATE_MUTATION = """
    mutation UpdateRelease($data: GiddReleaseUpdateInputType!) {
      updateGiddRelease(data: $data) {
        ok
        errors
        result { id revisionNote lastModifiedBy { id } }
      }
    }
"""

COLUMNS = ("iso3", "year", "cause", "category")


def make_sheet(rows, columns=COLUMNS) -> bytes:
    """An .xlsx with a Data sheet; a None row is left blank."""
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.title = "Data"
    worksheet.append(list(columns))
    for number, row in enumerate(rows, start=2):
        for index, column in enumerate(columns, start=1):
            worksheet.cell(row=number, column=index, value=(row or {}).get(column))
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def patch_sheet(content: bytes, pattern: str, replacement: str) -> bytes:
    """The workbook with its first sheet's XML edited, for what openpyxl cannot write."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(content)) as source, zipfile.ZipFile(buffer, "w") as target:
        for name in source.namelist():
            data = source.read(name)
            if name == "xl/worksheets/sheet1.xml":
                text, count = re.subn(pattern, replacement, data.decode())
                assert count, pattern
                data = text.encode()
            target.writestr(name, data)
    return buffer.getvalue()


class TestSaveGiddReleaseRevisions(HelixGraphQLTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.admin = create_user_with_role(
            USER_ROLE.ADMIN.name,
            monitoring_sub_region=MonitoringSubRegionFactory.create().id,
        )
        self.afg = CountryFactory.create(iso3="AFG")
        self.npl = CountryFactory.create(iso3="NPL")
        self.release = make_release()  # A draft.

    def _row(self, iso3="AFG", year=2023, cause="CONFLICT", category="NEW_DISPLACEMENT"):
        return {"iso3": iso3, "year": year, "cause": cause, "category": category}

    def _revision(self, release=None, country=None, year=2023):
        return GiddReleaseRevision.objects.create(
            release=release or self.release,
            country=country or self.afg,
            year=year,
            cause=Crisis.CRISIS_TYPE.CONFLICT,
            category=Figure.FIGURE_CATEGORY_TYPES.NEW_DISPLACEMENT,
        )

    def _upload(self, content: bytes, filename="revisions.xlsx", release_id=None, **variables):
        """POST the mutation as a multipart upload."""
        file = io.BytesIO(content)
        file.name = filename
        variables.update(releaseId=self.release.id if release_id is None else release_id, file=None)
        return self._client.post(
            "/graphql",
            data={
                "operations": json.dumps({"query": SAVE_MUTATION, "variables": variables}),
                "map": json.dumps({"0": ["variables.file"]}),
                "0": file,
            },
        )

    def _save(self, rows, **kwargs):
        return self._save_file(make_sheet(rows), **kwargs)

    def _save_file(self, content, **kwargs):
        response = self._upload(content, **kwargs)
        self.assertResponseNoErrors(response)
        return response.json()["data"]["saveGiddReleaseRevisions"]

    def _update_release(self, **data):
        response = self.query(RELEASE_UPDATE_MUTATION, variables={"data": {"id": self.release.id, **data}})
        self.assertResponseNoErrors(response)
        return response.json()["data"]["updateGiddRelease"]

    def _published_live(self, completed_days_ago):
        make_log(self.release, self.admin, StatusLog.Status.SUCCESS, completed_days_ago=completed_days_ago)
        return make_live(self.release)

    def _ids(self):
        return list(GiddReleaseRevision.objects.order_by("id").values_list("id", flat=True))

    @staticmethod
    def _row_errors(content):
        """{sheet row number: errors} from the revisions field's array errors."""
        field = next(error for error in content["errors"] if error["field"] == "revisions")
        return {each["key"]: each for each in field["arrayErrors"]}

    # --- save -------------------------------------------------------------------------------

    def test_adds_rows_to_an_empty_release(self):
        self.force_login(self.admin)
        content = self._save([self._row(), self._row(iso3="NPL", cause="DISASTER", category="IDPS")])
        self.assertTrue(content["ok"], content)
        self.assertEqual(len(content["result"]), 2)
        self.assertEqual(content["deletedResult"], [])
        self.assertEqual(
            set(self.release.revisions.values_list("country_id", "year", "cause", "category")),
            {
                (self.afg.id, 2023, Crisis.CRISIS_TYPE.CONFLICT, Figure.FIGURE_CATEGORY_TYPES.NEW_DISPLACEMENT),
                (self.npl.id, 2023, Crisis.CRISIS_TYPE.DISASTER, Figure.FIGURE_CATEGORY_TYPES.IDPS),
            },
        )
        self.release.refresh_from_db()
        self.assertEqual(self.release.last_modified_by, self.admin)

    def test_replaces_every_row_of_the_release(self):
        old = [self._revision(), self._revision(year=2020)]
        self.force_login(self.admin)
        content = self._save([self._row(year=2020), self._row(iso3="NPL")])
        self.assertTrue(content["ok"], content)
        self.assertEqual({row["id"] for row in content["deletedResult"]}, {str(r.id) for r in old})
        self.assertFalse(GiddReleaseRevision.objects.filter(id__in=[r.id for r in old]).exists())
        self.assertEqual(self.release.revisions.count(), 2)

    def test_the_filled_template_can_be_uploaded(self):
        with tempfile.NamedTemporaryFile(suffix=".xlsx") as tmp:
            call_command("import_gidd_release_revisions", make_template=tmp.name)
            workbook = load_workbook(tmp.name)
        self.assertEqual([cell.value for cell in workbook["Data"][1]], list(COLUMNS))
        readme = [value for row in workbook["README"].values for value in row if value]
        self.assertIn("NEW_DISPLACEMENT", readme)
        self.assertNotIn("RETURNEES", readme)
        workbook["Data"].append(["AFG", 2023, "CONFLICT", "IDPS"])
        buffer = io.BytesIO()
        workbook.save(buffer)
        self.force_login(self.admin)
        content = self._save_file(buffer.getvalue())
        self.assertTrue(content["ok"], content)
        self.assertEqual(self.release.revisions.count(), 1)

    # --- file -------------------------------------------------------------------------------

    def test_unusable_files_are_refused_and_nothing_is_deleted(self):
        existing = self._revision()
        self.force_login(self.admin)
        good = make_sheet([self._row()])
        for name, content, filename, message in (
            ("no rows", make_sheet([]), "a.xlsx", "The file is empty."),
            ("blank rows", make_sheet([None, None]), "a.xlsx", "The file is empty."),
            ("no header", make_sheet([], columns=()), "a.xlsx", "empty"),
            ("zero bytes", b"", "a.xlsx", "The file is empty."),
            ("not a workbook", b"iso3,year", "a.xlsx", "not a valid .xlsx"),
            ("damaged", good[: len(good) // 2], "a.xlsx", "not a valid .xlsx"),
            ("wrong extension", good, "a.csv", "Only an .xlsx file"),
            ("unknown column", make_sheet([self._row()], columns=(*COLUMNS, "note")), "a.xlsx", "Unknown column(s): note"),
        ):
            with self.subTest(name):
                result = self._save_file(content, filename=filename)
                self.assertFalse(result["ok"])
                self.assertEqual([error["field"] for error in result["errors"]], ["file"])
                self.assertIn(message, result["errors"][0]["messages"])
                self.assertEqual(self._ids(), [existing.id])

    def test_files_openpyxl_fails_on_are_refused_cleanly(self):
        existing = self._revision()
        self.force_login(self.admin)
        good = make_sheet([self._row()])
        charts = Workbook()
        charts.remove(charts.active)
        charts.create_chartsheet("Data").add_chart(BarChart())
        chart_buffer = io.BytesIO()
        charts.save(chart_buffer)
        other_zip = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(good)) as source, zipfile.ZipFile(other_zip, "w") as target:
            for name in source.namelist():
                target.writestr(name, b"<broken" if name == "xl/workbook.xml" else source.read(name))
        far_row = patch_sheet(good, r'r="2"', 'r="1048577"')
        far_row = patch_sheet(far_row, r'r="([A-D])2"', r'r="\g<1>1048577"')
        for name, content, message in (
            ("chart sheet", chart_buffer.getvalue(), "no worksheet"),
            ("malformed workbook xml", other_zip.getvalue(), "not a valid .xlsx"),
            ("row past the last one", far_row, "past 1048576"),
        ):
            with self.subTest(name):
                result = self._save_file(content)
                self.assertFalse(result["ok"])
                self.assertEqual([error["field"] for error in result["errors"]], ["file"])
                self.assertIn(message, result["errors"][0]["messages"])
                self.assertEqual(self._ids(), [existing.id])

    def test_a_wrong_stored_sheet_size_drops_no_rows(self):
        self.force_login(self.admin)
        content = make_sheet([self._row(year=year) for year in (2020, 2021, 2022)])
        for size in ("A1", "A1:D2", "A1:B4"):
            with self.subTest(size):
                result = self._save_file(patch_sheet(content, r'<dimension ref="[^"]*"', f'<dimension ref="{size}"'))
                self.assertTrue(result["ok"], result)
                self.assertEqual(len(result["result"]), 3)

    def test_formulas_without_a_result_are_refused(self):
        existing = self._revision()
        self.force_login(self.admin)
        formulas = {"iso3": '=UPPER("npl")', "year": "=2021", "cause": '=UPPER("conflict")', "category": '=UPPER("idps")'}
        for name, row in (("whole row", formulas), ("one cell", {**self._row(), "year": "=2021"})):
            with self.subTest(name):
                result = self._save([self._row(), row])
                self.assertFalse(result["ok"])
                self.assertEqual([error["field"] for error in result["errors"]], ["file"])
                self.assertIn("Row 3 has formula(s) without a result", result["errors"][0]["messages"])
                self.assertEqual(self._ids(), [existing.id])

    def test_other_releases_are_untouched(self):
        other = self._revision(release=make_release(version="2"))
        self.force_login(self.admin)
        self.assertTrue(self._save([self._row(iso3="NPL")])["ok"])
        self.assertTrue(GiddReleaseRevision.objects.filter(id=other.id).exists())

    def test_iso3_is_matched_case_insensitively(self):
        self.force_login(self.admin)
        content = self._save([self._row(iso3="afg")])
        self.assertTrue(content["ok"], content)
        self.assertEqual(content["result"][0]["country"]["id"], str(self.afg.id))

    # --- validation -------------------------------------------------------------------------

    def test_every_bad_row_is_reported_by_its_sheet_row_and_nothing_is_written(self):
        existing = self._revision()
        self.force_login(self.admin)
        good = self._row(year=2020)
        unknown_iso3 = self._row(iso3="XXX")
        bad_cause = self._row(cause="OTHER")
        bad_category = self._row(category="RETURNEES")
        no_year = self._row(year=None)
        # The blank row is skipped but still counts towards the row numbers.
        content = self._save([good, unknown_iso3, None, bad_cause, bad_category, no_year])
        self.assertFalse(content["ok"])
        errors = self._row_errors(content)
        self.assertEqual(set(errors), {"3", "5", "6", "7"})
        self.assertIn("iso3", str(errors["3"]))
        self.assertIn("cause", str(errors["5"]))
        self.assertIn("category", str(errors["6"]))
        self.assertIn("year", str(errors["7"]))
        self.assertEqual(self._ids(), [existing.id])

    def test_the_data_sheet_is_never_guessed(self):
        existing = self._revision()
        self.force_login(self.admin)
        for name, ok in (("Data", True), ("data", True), (" DATA ", True), ("Rows", False)):
            with self.subTest(name):
                workbook = load_workbook(io.BytesIO(make_sheet([self._row(year=2020)])))
                sheet = workbook["Data"]
                sheet.title = "Renamed"  # openpyxl numbers a title that differs from the current one only in case.
                sheet.title = name
                # An older copy in the same shape, left open when the file was saved.
                old = workbook.create_sheet("Old")
                for row in (COLUMNS, ("NPL", 2011, "CONFLICT", "IDPS")):
                    old.append(row)
                workbook.active = 1
                buffer = io.BytesIO()
                workbook.save(buffer)
                result = self._save_file(buffer.getvalue())
                self.assertEqual(result["ok"], ok, result)
                if ok:
                    self.assertEqual([row["year"] for row in result["result"]], [2020])
                    existing = self.release.revisions.get()
                else:
                    self.assertIn("No sheet is named 'Data'", result["errors"][0]["messages"])
                    self.assertEqual(self._ids(), [existing.id])

    def test_several_sheets_named_like_data_are_refused(self):
        self.force_login(self.admin)
        workbook = Workbook()
        workbook.active.title = "data"
        workbook.create_sheet("DATA ")
        buffer = io.BytesIO()
        workbook.save(buffer)
        result = self._save_file(buffer.getvalue())
        self.assertFalse(result["ok"])
        self.assertIn("Several sheets are named like 'Data'", result["errors"][0]["messages"])

    def test_an_iso3_shared_by_two_countries_is_refused(self):
        CountryFactory.create(iso3="npl")
        self.force_login(self.admin)
        content = self._save([self._row(iso3="NPL")])
        self.assertFalse(content["ok"])
        self.assertIn("Several countries", str(self._row_errors(content)["2"]))
        self.assertTrue(self._save([self._row(iso3="AFG")])["ok"])

    def test_text_too_long_for_an_excel_cell_is_refused(self):
        self.force_login(self.admin)
        for length, ok in ((RELEASE_TEXT_MAX_LENGTH, True), (RELEASE_TEXT_MAX_LENGTH + 1, False)):
            with self.subTest(length):
                self.assertEqual(self._save([self._row()], revisionNote="x" * length)["ok"], ok)
                for field in ("notes", "citation", "revisionNote"):
                    response = self.query(
                        RELEASE_UPDATE_MUTATION, variables={"data": {"id": self.release.id, field: "x" * length}}
                    )
                    self.assertEqual(response.json()["data"]["updateGiddRelease"]["ok"], ok, field)

    def test_a_template_path_that_cannot_be_written_is_a_command_error(self):
        with self.assertRaisesMessage(CommandError, "Could not write the template"):
            call_command("import_gidd_release_revisions", make_template="/no/such/folder/revisions.xlsx")

    def test_impossible_years_are_refused(self):
        self.force_login(self.admin)
        this_year = timezone.now().year
        for year in (0, -2023, 1899, this_year + 1, 20233):
            with self.subTest(year):
                content = self._save([self._row(year=year)])
                self.assertFalse(content["ok"])
                self.assertIn("The year must be between", str(self._row_errors(content)["2"]))
        self.assertTrue(self._save([self._row(year=1900), self._row(year=this_year)])["ok"])

    def test_stored_enum_numbers_are_refused(self):
        existing = self._revision()
        self.force_login(self.admin)
        for column, values in (("cause", (0, 1, "0", "1", 1.0)), ("category", (0, 6, "0", "6"))):
            for value in values:
                with self.subTest(column=column, value=value):
                    content = self._save([self._row(**{column: value})])
                    self.assertFalse(content["ok"])
                    self.assertIn(column, str(self._row_errors(content)["2"]))
                    self.assertEqual(self._ids(), [existing.id])

    def test_repeated_rows_are_reported_on_each_repeat(self):
        existing = self._revision()
        self.force_login(self.admin)
        first, repeat, other = self._row(year=2020), self._row(year=2020), self._row(iso3="NPL")
        content = self._save([first, repeat, other])
        self.assertFalse(content["ok"])
        self.assertEqual(set(self._row_errors(content)), {"2", "3"})
        self.assertEqual(self._ids(), [existing.id])

    def test_file_over_the_row_limit_is_refused(self):
        self.force_login(self.admin)
        countries = [CountryFactory.create(iso3=f"X{i:02}").iso3 for i in range(26)]
        rows = [
            self._row(iso3=iso3, year=year, cause=cause, category=category)
            for iso3 in countries
            for year in range(1920, 2020)
            for cause in ("CONFLICT", "DISASTER")
            for category in ("IDPS", "NEW_DISPLACEMENT")
        ][: MAX_ROWS + 1]
        self.assertEqual(len(rows), MAX_ROWS + 1)
        content = self._save(rows)
        self.assertFalse(content["ok"])
        self.assertEqual([error["field"] for error in content["errors"]], ["file"])
        self.assertIn("At most 10000", content["errors"][0]["messages"])
        self.assertFalse(GiddReleaseRevision.objects.exists())
        self.assertTrue(self._save([None, *rows[:MAX_ROWS]])["ok"])  # The blank row is not counted.
        self.assertEqual(self.release.revisions.count(), MAX_ROWS)

    def test_unknown_release(self):
        self.force_login(self.admin)
        self.assertFalse(self._save([self._row()], release_id=0)["ok"])
        self.assertFalse(GiddReleaseRevision.objects.exists())

    # --- edit rule (same as release metadata) -----------------------------------------------

    def test_live_release_is_open_with_no_time_limit(self):
        self._published_live(completed_days_ago=30)
        self.force_login(self.admin)
        self.assertTrue(self._save([self._row()])["ok"])
        self.assertEqual(self.release.revisions.count(), 1)

    def test_published_release_that_is_no_longer_live_is_refused(self):
        self._published_live(completed_days_ago=1)
        make_live(make_release(version="2"))  # Another release goes live.
        self.release.refresh_from_db()
        revision = self._revision()
        self.force_login(self.admin)
        content = self._save([self._row(iso3="NPL")])
        self.assertFalse(content["ok"])
        self.assertIn(str(GiddRelease.NOT_EDITABLE_MESSAGE), str(content["errors"]))
        self.assertEqual(self._ids(), [revision.id])
        self.release.refresh_from_db()
        self.assertIsNone(self.release.last_modified_by)

    # --- permission -------------------------------------------------------------------------

    def test_only_release_managers_can_save(self):
        revision = self._revision()
        for role in (
            USER_ROLE.REGIONAL_COORDINATOR,
            USER_ROLE.MONITORING_EXPERT,
            USER_ROLE.DIRECTORS_OFFICE,
            USER_ROLE.REPORTING_TEAM,
            USER_ROLE.GUEST,
        ):
            with self.subTest(role=role.name):
                user = create_user_with_role(role.name, monitoring_sub_region=MonitoringSubRegionFactory.create().id)
                self.force_login(user)
                self.assertResponseErrors(self._upload(make_sheet([self._row(iso3="NPL")])))
        self.assertEqual(self._ids(), [revision.id])

    def test_anonymous_is_refused(self):
        self.assertResponseErrors(self._upload(make_sheet([self._row()])))
        self.assertFalse(GiddReleaseRevision.objects.exists())

    # --- revision note (with the upload) ----------------------------------------------------

    def _note(self):
        self.release.refresh_from_db()
        return self.release.revision_note

    def test_a_note_is_saved_with_the_rows(self):
        self.force_login(self.admin)
        self.assertTrue(self._save([self._row()], revisionNote="New note.")["ok"])
        self.assertEqual(self._note(), "New note.")
        self.assertEqual(self.release.last_modified_by, self.admin)

    def test_a_blank_note_keeps_the_current_one(self):
        GiddRelease.objects.filter(id=self.release.id).update(revision_note="Old note.")
        self.force_login(self.admin)
        for variables in ({}, {"revisionNote": None}, {"revisionNote": ""}, {"revisionNote": "  "}):
            with self.subTest(variables):
                self.assertTrue(self._save([self._row()], **variables)["ok"])
                self.assertEqual(self._note(), "Old note.")

    def test_the_note_is_not_saved_when_the_file_is_refused(self):
        GiddRelease.objects.filter(id=self.release.id).update(revision_note="Old note.")
        self.force_login(self.admin)
        for rows in ([], [self._row(iso3="XXX")]):
            with self.subTest(rows):
                self.assertFalse(self._save(rows, revisionNote="New note.")["ok"])
                self.assertEqual(self._note(), "Old note.")

    # --- revision note (through updateGiddRelease) ------------------------------------------

    def test_sets_and_clears_the_revision_note(self):
        self.force_login(self.admin)
        content = self._update_release(revisionNote="Every IDPs figure was updated.")
        self.assertTrue(content["ok"], content)
        self.assertEqual(content["result"]["revisionNote"], "Every IDPs figure was updated.")
        self.assertEqual(content["result"]["lastModifiedBy"]["id"], str(self.admin.id))
        self.assertTrue(self._update_release(revisionNote="")["ok"])
        self.release.refresh_from_db()
        self.assertIsNone(self.release.revision_note)

    def test_note_only_edit_on_the_live_release_starts_no_data_run(self):
        self._published_live(completed_days_ago=1)
        runs = StatusLog.objects.count()
        self.force_login(self.admin)
        self.assertTrue(self._update_release(revisionNote="Note.")["ok"])
        self.assertEqual(StatusLog.objects.count(), runs)

    def test_note_on_a_published_release_that_is_no_longer_live_is_refused(self):
        self._published_live(completed_days_ago=1)
        make_live(make_release(version="2"))
        self.force_login(self.admin)
        self.assertFalse(self._update_release(revisionNote="Note.")["ok"])
