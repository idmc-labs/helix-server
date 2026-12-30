from apps.contrib.management.base import BaseImportCommand, EnumLookup
from apps.crisis.models import Crisis
from apps.entry.models import Figure
from apps.gidd.models import GiddReleaseRevision
from apps.gidd.revision_import import MAX_ROWS
from apps.gidd.serializers import GiddReleaseRevisionSerializer


class RevisionEnumLookup(EnumLookup):
    """Lists only the members a revision may use."""

    def __init__(self, field, enum_cls, members):
        super().__init__(field, enum_cls)
        self.members = members

    def enumerate_values(self):
        return [member.name for member in self.members]


class Command(BaseImportCommand):
    help = (
        "Use --make-template to generate a blank .xlsx template for a GIDD release's revisions. "
        "The filled sheet is uploaded to Helix, not imported by this command."
    )

    model = GiddReleaseRevision
    create_serializer = GiddReleaseRevisionSerializer
    update_serializer = GiddReleaseRevisionSerializer
    # An upload replaces every row, so no column names an existing one.
    match_columns = ()

    lookups = [
        RevisionEnumLookup("cause", Crisis.CRISIS_TYPE, GiddReleaseRevisionSerializer.CAUSES),
        RevisionEnumLookup("category", Figure.FIGURE_CATEGORY_TYPES, GiddReleaseRevisionSerializer.CATEGORIES),
    ]

    # Template only: the import itself is the saveGiddReleaseRevisions mutation.
    def add_arguments(self, parser):
        parser.add_argument(
            "--make-template",
            dest="make_template",
            type=str,
            metavar="OUT_PATH",
            required=True,
            help="Write a blank import template to OUT_PATH and exit.",
        )

    def handle(self, *args, **options):
        super().handle(make_template=options["make_template"])

    def template_usage(self):
        return [
            f"Fill in the '{self.DATA_SHEET}' sheet, one row per revised figure.",
            "Uploading the file REPLACES every revision of the release, so list all of them, not only the new ones.",
            "Every column is required in every row, and a figure may be listed only once.",
            "If any row has an error, nothing is saved.",
            f"A file may hold at most {MAX_ROWS} rows.",
            "Choice values are case-sensitive and must match the Allowed Choices exactly.",
            "Any column not listed under Template Shape is rejected.",
        ]

    def column_notes(self):
        return {
            **super().column_notes(),
            "iso3": "ISO3 code of a country in Helix, e.g. NPL",
            "year": "1900 to the current year",
        }
