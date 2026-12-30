"""The README sheets are published prose, so they are pinned like any other published value.

Nothing read a README until these tests, which is how four hand-maintained copies of the same
document drifted apart and how the disaster workbook came to describe a tab it does not carry.
The assertions here are about the text the exports ship, not about the data underneath it.
"""

import datetime
import io
import json
import re
from io import StringIO

import openpyxl
from django.core.management import call_command
from django.test import TestCase

from apps.country.models import Country
from apps.gidd.management.commands.backfill_gidd_releases import REVISION_NOTE_SEPTEMBER_2026, REVISIONS
from apps.gidd.models import (
    GiddDisplacement,
    GiddFigure,
    GiddRelease,
    IdpsSaddEstimate,
    PublicFigureAnalysis,
    StatusLog,
)
from apps.gidd.readme_blocks import CITATION_INTRO
from apps.gidd.tests.test_gidd_release_mutations import make_release
from apps.gidd.views import DisaggregationViewSet, DisasterViewSet, DisplacementDataViewSet
from utils.factories import (
    CountryFactory,
    CountryRegionFactory,
    GeographicalGroupFactory,
    MonitoringSubRegionFactory,
    UserFactory,
)

# A README that names a sheet spells it exactly as the tab is spelled.
SHEET_REFERENCE = re.compile(r"\b\d_[A-Za-z][A-Za-z0-9_]*")

# Cells of a revision table are rendered one per column, joined the way the GeoJSON dump joins them.
COLUMN_SEPARATOR = "\t"


def _readme_lines(workbook):
    """The README as one string per row, plus the tab names of the workbook carrying it.

    Rows are joined the way the GeoJSON dump renders the same rows, so a workbook README and the
    GeoJSON README compare as equals.
    """
    buffer = io.BytesIO()
    workbook.save(buffer)
    buffer.seek(0)
    # data_only: a cell stored as a formula reads as blank, so text that became one goes missing.
    loaded = openpyxl.load_workbook(buffer, read_only=True, data_only=True)
    lines = [
        COLUMN_SEPARATOR.join("" if cell is None else str(cell) for cell in row) if row else ""
        for row in loaded["README"].values
    ]
    return lines, loaded.sheetnames


def _between(lines, heading, next_heading_prefix):
    """The non-empty lines between a heading and the next one."""
    first = lines.index(heading)
    last = next(i for i in range(first + 1, len(lines)) if lines[i].startswith(next_heading_prefix))
    return [line for line in lines[first + 1 : last] if line]


def _revision_tables(lines):
    """round heading -> the table rows that round publishes."""
    tables, heading = {}, None
    for line in lines:
        if line.startswith("FIGURES REVIEWED IN "):
            heading = line
            tables[heading] = []
        elif heading:
            cells = line.split(COLUMN_SEPARATOR)
            if len(cells) == 6 and cells[0] != "ISO3":
                tables[heading].append(tuple(cells))
    return tables


def _create_revision_countries():
    """A country for every ISO3 the published revision rounds name; the backfill needs them all."""
    region = CountryRegionFactory.create()
    sub_region = MonitoringSubRegionFactory.create()
    for iso3 in sorted({row[0] for rows in REVISIONS.values() for row in rows}):
        CountryFactory.create(iso3=iso3, idmc_short_name=iso3.title(), region=region, monitoring_sub_region=sub_region)


class GiddReadmeTestCase(TestCase):
    """Every GIDD README, built off empty querysets -- the prose does not depend on the rows.

    The releases are the backfilled ones: what the READMEs published before they read the database.
    """

    @classmethod
    def setUpTestData(cls):
        _create_revision_countries()
        call_command("backfill_gidd_releases", stdout=StringIO())
        cls._build_readmes(cls)

    def build_readmes(self):
        """Build them again after a change, for this test only: the class keeps the backfilled ones."""
        self._build_readmes(self)

    @staticmethod
    def _build_readmes(target):
        target.disaster, target.disaster_sheets = _readme_lines(DisasterViewSet()._export(GiddDisplacement.objects.none()))
        target.displacement, target.displacement_sheets = _readme_lines(
            DisplacementDataViewSet()._export(
                GiddDisplacement.objects.none(),
                PublicFigureAnalysis.objects.none(),
                IdpsSaddEstimate.objects.none(),
                None,
            )
        )
        target.disaggregation, target.disaggregation_sheets = _readme_lines(
            DisaggregationViewSet()._export_disaggregated_excel(
                "probe.xlsx", GiddFigure.objects.none(), PublicFigureAnalysis.objects.none()
            )
        )
        payload = json.loads(
            b"".join(DisaggregationViewSet()._export_disaggregated_geojson("probe", GiddFigure.objects.none())).decode()
        )
        target.geojson = payload["readme"].split("\n")

    def legacy_readmes(self):
        """The three exports publishing the unversioned document.

        The displacement export is README version 4, which deliberately revised this prose for
        itself; its own blocks are compared where they are still shared.
        """
        return {"disaster": self.disaster, "disaggregation": self.disaggregation, "geojson": self.geojson}


class TestSharedReadmeBlocks(GiddReadmeTestCase):
    """A block several exports publish must be one text, not several that resemble each other."""

    def test_the_description_is_one_text_across_the_exports_that_share_it(self):
        sections = {
            name: _between(lines, "DESCRIPTION:", "KEY DEFINITIONS:") for name, lines in self.legacy_readmes().items()
        }
        self.assertEqual(len(sections["disaster"]), 4, sections["disaster"])
        self.assertEqual(sections["disaster"], sections["disaggregation"])
        self.assertEqual(sections["disaster"], sections["geojson"])

    def test_the_key_definitions_are_one_text_across_the_exports_that_share_them(self):
        sections = {
            name: _between(lines, "KEY DEFINITIONS:", "USE LICENSE:") for name, lines in self.legacy_readmes().items()
        }
        self.assertEqual(len(sections["disaggregation"]), 5, sections["disaggregation"])
        self.assertEqual(sections["disaggregation"], sections["geojson"])
        # The disaster workbook reports disaster flows alone, so its block is the shared one minus
        # the conflict trigger -- not a separately worded block that happens to be shorter.
        self.assertEqual(
            sections["disaster"],
            [line for line in sections["disaggregation"] if not line.startswith("Conflict displacement:")],
        )

    def test_the_use_license_is_one_text_across_the_exports_that_share_it(self):
        licenses = {
            name: [line for line in lines if line.startswith("USE LICENSE:")]
            for name, lines in self.legacy_readmes().items()
        }
        self.assertEqual([len(value) for value in licenses.values()], [1, 1, 1], licenses)
        self.assertEqual(len({tuple(value) for value in licenses.values()}), 1, licenses)

    def test_the_coverage_is_one_text_across_the_exports_that_share_it(self):
        coverage = {
            name: [line for line in lines if line.startswith("COVERAGE:")][0]
            for name, lines in self.legacy_readmes().items()
        }
        self.assertEqual(coverage["disaggregation"], coverage["geojson"])
        # The disaster workbook claims no conflict coverage, so this one is legitimately its own.
        self.assertNotIn("conflict", coverage["disaster"])

    def test_the_revision_tables_are_one_set_across_the_exports_that_share_them(self):
        displacement = _revision_tables(self.displacement)
        disaggregation = _revision_tables(self.disaggregation)
        geojson = _revision_tables(self.geojson)
        self.assertTrue(displacement, "no revision round was published at all")
        self.assertEqual(displacement, disaggregation)
        self.assertEqual(displacement, geojson)

    def test_the_disaster_revision_tables_are_the_subset_that_workbook_can_report(self):
        full = _revision_tables(self.displacement)
        disaster = _revision_tables(self.disaster)
        self.assertEqual(sorted(full), sorted(disaster))
        for heading, rows in full.items():
            expected = [row for row in rows if row[4] == "Disaster" and row[5] == "Internal Displacements"]
            self.assertEqual(disaster[heading], expected, heading)


class TestReadmeNamesOnlyItsOwnSheets(GiddReadmeTestCase):
    """The general form of the defect where the disaster README pointed at a tab it lacks."""

    def test_no_readme_names_a_sheet_its_own_workbook_does_not_contain(self):
        workbooks = {
            "disaster": (self.disaster, self.disaster_sheets),
            "displacement": (self.displacement, self.displacement_sheets),
            "disaggregation": (self.disaggregation, self.disaggregation_sheets),
        }
        for name, (lines, sheetnames) in workbooks.items():
            named = set(SHEET_REFERENCE.findall("\n".join(lines)))
            self.assertTrue(named, f"the {name} README names no sheet at all, so this proves nothing")
            self.assertEqual(named - set(sheetnames), set(), f"the {name} README names sheets it does not carry")

    def test_the_geojson_readme_points_at_no_workbook_tab(self):
        # A GeoJSON dump is a single document, so a reader has no tab to be sent to.
        self.assertNotIn("2_Context_Displacement_data", "\n".join(self.geojson))


class TestReadmeFromReleases(GiddReadmeTestCase):
    """The header, CHANGELOG and revision rounds are read from GiddRelease (A10.2.1 - A10.2.3)."""

    CHANGELOG_HEADER = COLUMN_SEPARATOR.join(["Version", "Date", "Notes"])

    def readmes(self):
        return {**self.legacy_readmes(), "displacement": self.displacement}

    @staticmethod
    def _starting_with(lines, prefix):
        return [line for line in lines if line.startswith(prefix)]

    # --- header -----------------------------------------------------------------------------

    def test_the_header_describes_the_live_release_not_the_last_run(self):
        log = StatusLog.objects.create(triggered_by=UserFactory.create(), status=StatusLog.Status.SUCCESS)
        StatusLog.objects.filter(id=log.id).update(completed_at=datetime.datetime(2030, 1, 2, tzinfo=datetime.timezone.utc))
        GiddRelease.objects.filter(is_live=True).update(
            version="4.1", release_date=datetime.date(2026, 10, 5), citation="IDMC. My citation."
        )
        self.build_readmes()
        for name, lines in self.readmes().items():
            with self.subTest(name):
                self.assertEqual(self._starting_with(lines, "LAST UPDATE:"), ["LAST UPDATE: October 05, 2026"])
                self.assertEqual(self._starting_with(lines, "All derived work"), [f"{CITATION_INTRO} IDMC. My citation."])
                # OD-42: only the displacement export publishes the version.
                self.assertEqual(
                    self._starting_with(lines, "README VERSION:"),
                    ["README VERSION: 4.1"] if name == "displacement" else [],
                )

    def test_without_a_live_release_the_exports_still_build(self):
        GiddRelease.objects.update(is_live=False)
        self.build_readmes()
        for name, lines in self.readmes().items():
            with self.subTest(name):
                self.assertIn("LAST UPDATE: NA", lines)
                self.assertNotIn("CITATION:", lines)

    # --- changelog --------------------------------------------------------------------------

    def _changelog(self):
        start = self.displacement.index(self.CHANGELOG_HEADER)
        return [line.split(COLUMN_SEPARATOR) for line in self.displacement[start + 1 :]]

    def test_the_changelog_lists_visible_releases_newest_first(self):
        self.assertEqual(
            [row[:2] for row in self._changelog()],
            [["4", "September 1, 2026"], ["3.1", "May 12, 2026"], ["3.0", "May 13, 2025"], ["2.0", "January 31, 2025"]],
        )
        self.assertEqual(self._changelog()[2][2], "Added May 2025 revision round (61 figures).")
        for name, lines in self.legacy_readmes().items():
            self.assertNotIn("CHANGELOG", lines, name)

    def test_hidden_and_draft_releases_are_not_published(self):
        GiddRelease.objects.filter(version="3.1").update(is_visible_in_gidd=False)
        # set_gidd_release_visibility accepts a draft, which is still unpublished.
        make_release(version="5-draft", release_date="2027-05-01", is_visible_in_gidd=True, revision_note="Draft note")
        self.build_readmes()
        self.assertEqual([row[0] for row in self._changelog()], ["4", "3.0", "2.0"])
        for name, lines in self.readmes().items():
            with self.subTest(name):
                self.assertNotIn("Draft note", lines)
                self.assertEqual(
                    list(_revision_tables(lines)),
                    [
                        "FIGURES REVIEWED IN SEPTEMBER 2026",
                        "FIGURES REVIEWED IN MAY 2025",
                        "FIGURES REVIEWED IN JANUARY 2025",
                    ],
                )

    def test_control_characters_in_a_release_do_not_break_the_exports(self):
        GiddRelease.objects.filter(is_live=True).update(notes="A\x0bB", citation="C\x0bD", revision_note="E\x0bF")
        self.build_readmes()
        self.assertEqual(self._changelog()[0][2], "AB")

    # --- revision rounds --------------------------------------------------------------------

    def test_release_text_is_never_a_formula(self):
        note, changelog = '=HYPERLINK("http://example.invalid", "note")', "=== New data ==="
        GiddRelease.objects.filter(is_live=True).update(revision_note=note, notes=changelog)
        self.build_readmes()
        for lines in (self.displacement, self.disaster, self.disaggregation, self.geojson):
            self.assertIn(note, lines)
        self.assertTrue(any(line.endswith(changelog) for line in self.displacement))

    def test_every_published_row_is_kept_in_order(self):
        # REVISIONS holds the rows as they were published before the exports read the database.
        months = {1: "JANUARY", 5: "MAY", 9: "SEPTEMBER"}
        expected = {
            f"FIGURES REVIEWED IN {months[month]} {year}": [
                (iso3, str(figure_year), cause, category) for iso3, figure_year, cause, category in rows
            ]
            for (year, month), rows in REVISIONS.items()
        }
        for name in ("displacement", "disaggregation", "geojson"):
            tables = _revision_tables(getattr(self, name))
            self.assertEqual({h: [(r[0], *r[3:]) for r in rows] for h, rows in tables.items()}, expected, name)

    def test_the_revision_note_is_under_its_heading_in_every_export(self):
        for name, lines in self.readmes().items():
            with self.subTest(name):
                heading = lines.index("FIGURES REVIEWED IN SEPTEMBER 2026")
                self.assertEqual(lines[heading + 1], REVISION_NOTE_SEPTEMBER_2026)
                self.assertEqual(lines.count(REVISION_NOTE_SEPTEMBER_2026), 1)

    def test_the_americas_stay_one_published_region(self):
        usa = Country.objects.get(iso3="USA")
        for group, published in [
            ("North America", "The Americas"),
            ("Latin America and the Caribbean", "The Americas"),
            ("South Asia", "South Asia"),
        ]:
            usa.geographical_group = GeographicalGroupFactory.create(name=group)
            usa.save()
            self.build_readmes()
            rows = _revision_tables(self.displacement)["FIGURES REVIEWED IN JANUARY 2025"]
            self.assertEqual(rows[-1][:3], ("USA", "Usa", published))
