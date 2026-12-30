from apps.contrib.management.base import (
    BaseImportCommand,
    EnumLookup,
    M2MByName,
    QualifiedFKByName,
)
from apps.country.models import Country
from apps.organization.models import Organization, SourceSubType
from apps.organization.serializers import OrganizationSerializer, OrganizationUpdateSerializer


class Command(BaseImportCommand):
    help = (
        "Bulk create/update organizations from an .xlsx sheet. Use --make-template to generate the template, "
        "prefilled with each organization's id, name and current subtype."
    )

    model = Organization
    create_serializer = OrganizationSerializer
    update_serializer = OrganizationUpdateSerializer

    # `parent` is intentionally not exposed for import.
    EXTRA_EXCLUDED_FIELDS = frozenset({"parent"})

    lookups = [
        EnumLookup("category", Organization.ORGANIZATION_CATEGORY),
        # A subtype is written "<source type> - <subtype>" (e.g. "Government - Other"): the names
        # repeat across types ("Other" is under Government and Civilians).
        QualifiedFKByName(
            "source_sub_type",
            SourceSubType,
            parent_lookup="source_type__name",
            child_lookup="name",
            separator=" - ",
        ),
        # NOTE: Not used because "parent" is in EXTRA_EXCLUDED_FIELDS
        # organization names are not unique, so disambiguating as
        # "<org name> - <country name>"
        QualifiedFKByName(
            "parent",
            Organization,
            parent_lookup="name",
            child_lookup="countries__idmc_short_name",
            separator=" - ",
            list_values=False,
        ),
        M2MByName("countries", Country, "iso3", list_values=False),
    ]

    def handle(self, *args, **options):
        super().handle(*args, **options)
        if options.get("make_template"):
            self._fill_template(options["make_template"])

    def _fill_template(self, path):
        """Add each organization's id, name and current subtype to the Data sheet, in
        the format the import reads back. The other columns stay blank, so importing the sheet back leaves
        them unchanged."""
        from openpyxl import load_workbook

        workbook = load_workbook(path)
        sheet = workbook[self.DATA_SHEET]
        columns = [str(cell.value) for cell in sheet[1]]
        separator = self.lookup_map["source_sub_type"].separator
        qs = Organization.objects.order_by("id").values_list(
            "id", "name", "source_sub_type__source_type__name", "source_sub_type__name"
        )
        for org_id, name, source_type, sub_type in qs.iterator(chunk_size=2000):
            row = {
                "id": org_id,
                "name": name,
                "source_sub_type": f"{source_type}{separator}{sub_type}" if sub_type else None,
            }
            sheet.append([row.get(column) for column in columns])
        workbook.save(path)
