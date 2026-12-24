"""Figure revision rounds published in the GIDD export READMEs."""

import typing

from django.db.models import Prefetch

from apps.common.utils import get_enum_label
from apps.country.models import Country
from apps.crisis.models import Crisis
from apps.entry.models import Figure

from .models import GiddRelease, GiddReleaseRevision
from .readme_blocks import Rows, authored_text

REVISION_TABLE_HEADER = ["ISO3", "Country", "Geographical region", "Year", "Figure cause", "Figure category"]

REVISIONS_HEADING = "HISTORICAL DATA REVISIONS AND CORRECTIONS"

METHODOLOGY_ROW = "Methodology: https://www.internal-displacement.org/monitoring-tools"

REVISIONS_INTRO = (
    "As part of our ongoing commitment to providing accurate and reliable internal displacement data, "
    "IDMC periodically releases updated figures for several countries and years where data was previously "
    "unavailable or required corrections. These revisions result from comprehensive methodological reviews "
    "and address discrepancies in earlier figures published in GIDD. All figures undergo expert validation. "
)

CONTEXT_TAB_SENTENCE = "A detailed account of changes is provided in tab {tab}. "

REVISIONS_CONTACT = "For inquiries: ch.datainfo@idmc.ch."

# NOTE: The README has always published these two geographical groups as one region. Without this
# mapping the region of already published rows would change.
PUBLISHED_REGIONS = {
    "North America": "The Americas",
    "Latin America and the Caribbean": "The Americas",
}


def _published_region(country: Country) -> str:
    group = country.geographical_group
    return PUBLISHED_REGIONS.get(group.name, group.name) if group else ""


def revision_block(release: GiddRelease) -> Rows:
    """Render the revision round of one release; its rows are the prefetched `revisions`."""
    # NOTE: The heading comes from the release date, not from the release name, which an Admin can edit freely.
    block = [[], [f"FIGURES REVIEWED IN {release.release_date:%B %Y}".upper()]]
    # NOTE: Printed even when the filters leave no rows below it, so every export carries the note.
    if note := authored_text(release.revision_note):
        block.append([note])
    block.append(list(REVISION_TABLE_HEADER))
    for revision in release.revisions.all():
        # NOTE: Name and region are read from the country as it is now, so correcting a country also
        # changes the older rounds. The export cache has to be cleared by hand after that.
        country = revision.country
        block.append(
            [
                country.iso3 or "",
                country.idmc_short_name,
                _published_region(country),
                str(revision.year),
                get_enum_label(revision.cause),
                get_enum_label(revision.category),
            ]
        )
    return block


def historical_revisions_block(
    cause: typing.Optional[Crisis.CRISIS_TYPE] = None,
    category: typing.Optional[Figure.FIGURE_CATEGORY_TYPES] = None,
    context_tab: typing.Optional[str] = None,
) -> Rows:
    """Render the revision round of every published, visible release, newest first.

    An export that reports a single cause or metric must not advertise revisions it does not
    carry: the disaster workbook holds only disaster flows, so passing cause and category keeps
    its tables to the rows a reader can actually find in the data. The headings and the revision
    notes are printed in every export.

    `context_tab` names the sheet carrying the per-figure account of the changes; an export
    without such a sheet must not point a reader at one.
    """
    intro = REVISIONS_INTRO
    if context_tab:
        intro += CONTEXT_TAB_SENTENCE.format(tab=context_tab)
    intro += REVISIONS_CONTACT

    # NOTE: Ordered by id to keep the order the rows were saved in, which is the published order.
    revisions = GiddReleaseRevision.objects.select_related("country__geographical_group").order_by("id")
    if cause is not None:
        revisions = revisions.filter(cause=cause)
    if category is not None:
        revisions = revisions.filter(category=category)

    # NOTE: published_in_gidd() skips drafts and hidden releases and sorts newest first. The filtered rows
    # are prefetched: one query for all releases instead of one per release.
    return [
        [REVISIONS_HEADING],
        [],
        [METHODOLOGY_ROW],
        [intro],
        *[
            row
            for release in GiddRelease.published_in_gidd().prefetch_related(Prefetch("revisions", queryset=revisions))
            for row in revision_block(release)
        ],
    ]
