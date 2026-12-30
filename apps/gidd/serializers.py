from django.utils import timezone
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _
from django_enumfield.contrib.drf import EnumField
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from apps.contrib.serializers import IntegerIDField, MetaInformationSerializerMixin, UpdateSerializerMixin
from apps.country.models import Country
from apps.crisis.models import Crisis
from apps.entry.models import Figure
from utils.common import round_and_remove_zero

from .models import (
    GiddDisplacement,
    GiddEventDisplacement,
    GiddRelease,
    GiddReleaseRevision,
    IdpsSaddEstimate,
    PublicFigureAnalysis,
    ReleaseMetadata,
    StatusLog,
)


class CountrySerializer(serializers.ModelSerializer):
    country_name = serializers.CharField(source="idmc_short_name", help_text="Short name of the country or territory.")

    iso3 = serializers.CharField(
        help_text="Represents the ISO 3166-1 alpha-3 code. The code 'AB9' is assigned to the Abyei Area."
    )

    class Meta:
        model = Country
        fields = (
            "iso2",
            "iso3",
            "country_name",
        )
        lookup_field = "id"


class ConflictSerializer(serializers.ModelSerializer):
    iso3 = serializers.CharField(
        help_text="Represents the ISO 3166-1 alpha-3 code. The code 'AB9' is assigned to the Abyei Area."
    )

    country_name = serializers.CharField(help_text="Short name of the country or territory.")

    year = serializers.IntegerField(help_text="Indicates the year for which displacement data are reported.")

    new_displacement_rounded = serializers.SerializerMethodField(
        help_text="Total number of internal displacements reported "
        '"(rounded figures at national level)" as a result of conflict '
        "and violence over the reporting year. Units are recorded as 'internal displacement flows'."
    )

    new_displacement = serializers.IntegerField(
        help_text="Total number of internal displacements reported "
        '"(not rounded)" as a result of conflict and violence over the '
        "reporting year. Units are recorded as 'internal displacement flows'."
    )

    total_displacement_rounded = serializers.SerializerMethodField(
        help_text='Total number of IDPs "(rounded figures at the national level)" '
        "as a result of conflict and violence as of the end of the reporting year. "
        "Units are recorded as 'People'."
    )

    total_displacement = serializers.IntegerField(
        help_text='Total number of IDPs "(not rounded)" '
        "as a result of conflict and violence as of the end of the reporting year."
        "Units are recorded as 'People'."
    )

    # A method field has no `source`, so the ordering filter cannot derive one. Rounding is
    # monotonic, so the raw column sorts identically and only refines ties.
    ORDERING_SOURCES = {
        "new_displacement_rounded": "new_displacement",
        "total_displacement_rounded": "total_displacement",
    }

    @extend_schema_field(OpenApiTypes.INT)
    def get_new_displacement_rounded(self, obj):
        return round_and_remove_zero(obj["new_displacement"])

    @extend_schema_field(OpenApiTypes.INT)
    def get_total_displacement_rounded(self, obj):
        return round_and_remove_zero(obj["total_displacement"])

    class Meta:
        # Instances are aggregate dicts, not rows; the model only drives field/schema generation.
        model = GiddDisplacement
        fields = (
            "iso3",
            "country_name",
            "year",
            "new_displacement",
            "new_displacement_rounded",
            "total_displacement_rounded",
            "total_displacement",
        )


class DisasterSerializer(serializers.ModelSerializer):
    iso3 = serializers.CharField(
        help_text="Represents the ISO 3166-1 alpha-3 code. The code 'AB9' is assigned to the Abyei Area."
    )

    country_name = serializers.CharField(help_text="Short name of the country or territory.")

    year = serializers.IntegerField(help_text="Indicates the year for which displacement data are reported.")

    event_name = serializers.CharField(
        help_text="Common or official event name for the event if available. "
        "Otherwise events are coded based on the country type of hazard location and event start date."
    )

    hazard_category_name = serializers.CharField(help_text="Hazard category based on the CRED EM-DAT classification.")

    hazard_sub_category_name = serializers.CharField(
        help_text="Hazard sub-category based on the CRED EM-DAT classification."
    )

    hazard_type_name = serializers.CharField(help_text="Hazard type as categorized by CRED EM-DAT.")

    hazard_sub_type_name = serializers.CharField(
        help_text="Specific sub-type of the hazard based on the CRED EM-DAT classification."
    )

    new_displacement = serializers.IntegerField(
        help_text='Total number of internal displacements reported "(not rounded)" '
        "as a result of disasters over the reporting year. "
        "Units are recorded as 'internal displacement flows' or 'internal displacement movements'."
    )

    new_displacement_rounded = serializers.IntegerField(
        help_text="Total number of internal displacements reported "
        '"(rounded figures at national level)" as a result of disasters '
        "over the reporting year. Units are recorded as 'internal displacement flows' or 'internal displacement movements'."
    )

    event_codes = serializers.SerializerMethodField(
        help_text="Unique codes such as the GLIDE number and "
        "other database-specific codes used to identify "
        "and track specific events across various databases.",
    )
    event_codes_type = serializers.SerializerMethodField()
    start_date = serializers.DateField(help_text="Approximated start date of the event.")
    end_date = serializers.DateField(help_text="Approximated end date of the event.")
    start_date_accuracy = serializers.CharField(
        help_text="This field describes the potential timeframe within which "
        "the event likely occurred. The values indicate the period around the date."
    )
    end_date_accuracy = serializers.CharField(
        help_text="This field describes the potential timeframe within which "
        "the event likely ended. The values indicate the period around the date."
    )

    @extend_schema_field({"type": "array", "items": {"type": "string"}})
    def get_event_codes(self, obj):
        return obj.all_country_event_codes

    @extend_schema_field({"type": "array", "items": {"type": "string"}})
    def get_event_codes_type(self, obj):
        return obj.all_country_event_codes_type

    class Meta:
        model = GiddEventDisplacement
        fields = (
            "iso3",
            "country_name",
            "year",
            "start_date",
            "start_date_accuracy",
            "end_date",
            "end_date_accuracy",
            "event_name",
            "new_displacement",
            "new_displacement_rounded",
            "total_displacement",
            "total_displacement_rounded",
            "hazard_category",
            "hazard_category_name",
            "hazard_sub_category",
            "hazard_sub_category_name",
            "hazard_type",
            "hazard_type_name",
            "hazard_sub_type",
            "hazard_sub_type_name",
            "event_codes",
            "event_codes_type",
        )
        # `GiddEventDisplacement` holds both causes, so the hazard columns are nullable for the
        # conflict rows. This endpoint serves disaster rows only, where they are always set, and
        # the published schema promised a required integer before the table was unified.
        extra_kwargs = {
            field: {"required": True, "allow_null": False}
            for field in ("hazard_category", "hazard_sub_category", "hazard_type", "hazard_sub_type")
        }
        lookup_field = "id"


class DisplacementDataSerializer(serializers.Serializer):
    iso3 = serializers.CharField(
        help_text="Represents the ISO 3166-1 alpha-3 code. The code 'AB9' is assigned to the Abyei Area."
    )
    country_name = serializers.CharField(help_text="Short name of the country or territory.")
    year = serializers.IntegerField(help_text="Indicates the year for which displacement data are reported.")
    conflict_total_displacement_rounded = serializers.SerializerMethodField(
        help_text='Total number of IDPs "(rounded figures at the national level)" '
        "as a result of conflict and violence as of the end of the reporting year. "
        "Units are recorded as 'People'."
    )
    conflict_total_displacement = serializers.IntegerField(
        help_text='Total number of IDPs "(not rounded)" '
        "as a result of conflict and violence as of the end of the reporting year."
        "Units are recorded as 'People'."
    )
    conflict_new_displacement_rounded = serializers.SerializerMethodField(
        help_text="Total number of internal displacements reported "
        '"(rounded figures at national level)" as a result of conflict '
        "and violence over the reporting year. Units are recorded as 'internal displacement flows'."
    )
    conflict_new_displacement = serializers.IntegerField(
        help_text="Total number of internal displacements reported "
        '"(not rounded)" as a result of conflict and violence over the '
        "reporting year. Units are recorded as 'internal displacement flows'."
    )
    disaster_new_displacement_rounded = serializers.SerializerMethodField(
        help_text="Total number of internal displacements reported "
        '"(rounded figures at national level)" as a result of disasters over the reporting year. '
        "Units are recorded as 'internal displacement flows'."
    )
    disaster_new_displacement = serializers.IntegerField(
        help_text='Total number of internal displacements reported "(not rounded)" as a '
        "result of disasters over the reporting year. "
        "Units are recorded as 'internal displacement flows'."
    )
    disaster_total_displacement_rounded = serializers.SerializerMethodField(
        help_text='Total number of IDPs "(rounded figures at national level)" as a '
        "result of disasters as of the end of the reporting year. "
        "Units are recorded as 'People'."
    )
    disaster_total_displacement = serializers.IntegerField(
        help_text='Total number of IDPs "(not rounded)" as a result'
        "of disasters as of the end of the reporting year. Units are recorded as 'People'."
    )

    ORDERING_SOURCES = {
        "conflict_new_displacement_rounded": "conflict_new_displacement",
        "conflict_total_displacement_rounded": "conflict_total_displacement",
        "disaster_new_displacement_rounded": "disaster_new_displacement",
        "disaster_total_displacement_rounded": "disaster_total_displacement",
    }

    @extend_schema_field(OpenApiTypes.INT)
    def get_conflict_new_displacement_rounded(self, obj):
        return round_and_remove_zero(obj["conflict_new_displacement"])

    @extend_schema_field(OpenApiTypes.INT)
    def get_conflict_total_displacement_rounded(self, obj):
        return round_and_remove_zero(obj["conflict_total_displacement"])

    @extend_schema_field(OpenApiTypes.INT)
    def get_disaster_new_displacement_rounded(self, obj):
        return round_and_remove_zero(obj["disaster_new_displacement"])

    @extend_schema_field(OpenApiTypes.INT)
    def get_disaster_total_displacement_rounded(self, obj):
        return round_and_remove_zero(obj["disaster_total_displacement"])


class PublicFigureAnalysisSerializer(serializers.ModelSerializer):
    figure_cause_name = serializers.SerializerMethodField(
        "get_figure_cause_name", help_text="Identifies the trigger of displacement such as conflict or disasters."
    )
    figure_category_name = serializers.SerializerMethodField(
        "get_figure_category_name",
        help_text="Categorizes the type of displacement metric. "
        'It details values for "Internal Displacements" (internal displacement flows) '
        'and Total Number of IDPs, "Total number of IDPs" as defined earlier in this document',
    )
    year = serializers.IntegerField(help_text="Indicates the year for which displacement data are reported.")
    iso3 = serializers.CharField(
        help_text="Represents the ISO 3166-1 alpha-3 code. The code 'AB9' is assigned to the Abyei Area."
    )
    figures_rounded = serializers.IntegerField(
        help_text="Displays rounded figures to provide a simplified view of the data "
        "that matches the figures reported in the Global Report on Internal Displacement (GRID)."
    )
    description = serializers.CharField(
        help_text="Provides contextual information about the data including sources and data limitations. "
        "It is essential for representing the analysis conducted by IDMC analysts. "
        "This field also details the methodology used, descriptions of sources,"
        "and outlines any caveats and challenges identified with the displacement figures reported."
    )
    figures = serializers.IntegerField(
        help_text="Represents the total number of internal displacements or IDPs. "
        "For internal displacements, units are recorded as 'internal displacement flows' "
        "or 'internal displacement movements'. For the total number of IDPs, units reflect "
        "the total number of people living in displacement."
    )

    def get_figure_cause_name(self, obj):
        return Crisis.CRISIS_TYPE.get(obj.figure_cause).label

    def get_figure_category_name(self, obj):
        return Figure.FIGURE_CATEGORY_TYPES.get(obj.figure_category).label

    class Meta:
        model = PublicFigureAnalysis
        fields = (
            "iso3",
            "year",
            "figure_cause",
            "figure_cause_name",
            "figure_category",
            "figure_category_name",
            "description",
            "figures",
            "figures_rounded",
            # TODO:
            # Add country_name
        )


class StatusLogSerializer(serializers.ModelSerializer):
    """Input validation for triggering a GIDD run (release required and must exist).

    Only validates; the run itself is started by tasks.start_gidd_update_run, which locks the
    release and applies the edit-window and active-run checks.
    """

    release = serializers.PrimaryKeyRelatedField(queryset=GiddRelease.objects.all(), required=True)

    class Meta:
        model = StatusLog
        fields = ("id", "triggered_by", "triggered_at", "completed_at", "status", "release")
        read_only_fields = ("triggered_at", "completed_at", "status")


class ReleaseMetadataSerializer(serializers.ModelSerializer):
    class Meta:
        model = ReleaseMetadata
        fields = ("pre_release_year", "release_year")

    def create(self, validated_data):
        user = self.context["request"].user
        validated_data["modified_by"] = user
        return ReleaseMetadata.objects.create(**validated_data)


class IdpsSaddEstimateSerializer(serializers.ModelSerializer):
    """
    Serializer for validating and processing data from IdpsSaddEstimate CSV files.
    Automatically computes 'iso3' and 'country_name' from the associated country.
    """

    class Meta:
        model = IdpsSaddEstimate
        exclude = ["iso3", "country_name"]  # This are calculated by country

    def validate(self, validated_data):
        validated_data = super().validate(validated_data)
        country = validated_data["country"]
        validated_data["country_name"] = country.idmc_short_name
        validated_data["iso3"] = country.iso3
        return validated_data


# An Excel cell holds 32,767 characters and openpyxl cuts the rest in silence. The exports print these
# texts in one cell, the citation after an introduction.
RELEASE_TEXT_MAX_LENGTH = 32000


class GiddReleaseSerializer(MetaInformationSerializerMixin, serializers.ModelSerializer):
    """Authored fields of a release.

    `is_live`, `is_visible_in_gidd` and `status` are absent on purpose: only generation sets them.
    """

    class Meta:
        model = GiddRelease
        fields = (
            "name",
            "version",
            "release_date",
            "notes",
            "citation",
        )
        extra_kwargs = {field: {"max_length": RELEASE_TEXT_MAX_LENGTH} for field in ("notes", "citation", "revision_note")}


class GiddReleaseUpdateSerializer(UpdateSerializerMixin, GiddReleaseSerializer):
    id = IntegerIDField(required=True)

    class Meta(GiddReleaseSerializer.Meta):
        # revision_note: same edit rule as the rest of the metadata (can_edit_metadata).
        fields = ("id", *GiddReleaseSerializer.Meta.fields, "revision_note")

    def validate_revision_note(self, revision_note):
        return revision_note or None


def _revision_label(iso3, year, cause, category) -> str:
    return f"{iso3} {year} {Crisis.CRISIS_TYPE(cause).label} {Figure.FIGURE_CATEGORY_TYPES(category).label}"


class EnumNameField(EnumField):
    """One of `members`, written by its name only: EnumField would also take the stored number."""

    default_error_messages = {"invalid_choice": _('"{input}" is not a valid choice. Use one of: {names}.')}

    def __init__(self, enum, members, **kwargs):
        self.members = {member.name: member.value for member in members}
        super().__init__(enum, **kwargs)

    def to_internal_value(self, data):
        if not isinstance(data, str) or data not in self.members:
            self.fail("invalid_choice", input=data, names=", ".join(self.members))
        return self.members[data]


class GiddReleaseRevisionSerializer(serializers.ModelSerializer):
    """One revised figure, by country ISO3. The release comes from the list serializer, never from the row.

    These fields are also the columns of the revision sheet (template and upload).
    """

    CAUSES = (Crisis.CRISIS_TYPE.CONFLICT, Crisis.CRISIS_TYPE.DISASTER)
    CATEGORIES = (Figure.FIGURE_CATEGORY_TYPES.IDPS, Figure.FIGURE_CATEGORY_TYPES.NEW_DISPLACEMENT)

    # Only catches typing mistakes; it is not the range of years a release covers.
    MIN_YEAR = 1900

    iso3 = serializers.CharField(write_only=True)
    cause = EnumNameField(enum=Crisis.CRISIS_TYPE, members=CAUSES)
    category = EnumNameField(enum=Figure.FIGURE_CATEGORY_TYPES, members=CATEGORIES)

    class Meta:
        model = GiddReleaseRevision
        fields = ("iso3", "year", "cause", "category")

    def _countries_by_iso3(self) -> dict:
        # Loaded once per save and shared by every row (the context is the root serializer's).
        if "countries_by_iso3" not in self.context:
            countries = self.context["countries_by_iso3"] = {}
            for country in Country.objects.exclude(iso3__isnull=True).exclude(iso3="").only("id", "iso3"):
                iso3 = country.iso3.upper()
                # ISO3 is not unique in the database: None marks a code that several countries share.
                countries[iso3] = None if iso3 in countries else country
        return self.context["countries_by_iso3"]

    def validate_iso3(self, iso3):
        iso3 = iso3.strip().upper()
        if iso3 not in self._countries_by_iso3():
            raise serializers.ValidationError(gettext("Unknown ISO3: %s.") % iso3)
        if self._countries_by_iso3()[iso3] is None:
            raise serializers.ValidationError(gettext("Several countries in Helix have the ISO3 %s.") % iso3)
        return iso3

    def validate_year(self, year):
        max_year = timezone.now().year
        if not self.MIN_YEAR <= year <= max_year:
            raise serializers.ValidationError(
                gettext("The year must be between %(min)s and %(max)s.") % {"min": self.MIN_YEAR, "max": max_year}
            )
        return year

    def validate(self, attrs):
        attrs = super().validate(attrs)
        attrs["country"] = self._countries_by_iso3()[attrs["iso3"]]
        return attrs


class GiddReleaseRevisionsSaveSerializer(serializers.Serializer):
    """The whole revision table of a release, as one set, read from the uploaded sheet.

    Every row is validated before anything is written. save() then replaces the release's rows
    (delete all, bulk create). Call inside transaction.atomic(): the release is row-locked while
    the edit rule is checked.
    """

    release = serializers.PrimaryKeyRelatedField(queryset=GiddRelease.objects.select_for_update())
    revisions = GiddReleaseRevisionSerializer(many=True, allow_empty=False)
    # Blank keeps the release's current note.
    revision_note = serializers.CharField(
        required=False,
        allow_blank=True,
        allow_null=True,
        max_length=RELEASE_TEXT_MAX_LENGTH,
    )

    def validate_release(self, release):
        if not release.can_edit_revisions():
            raise serializers.ValidationError(str(GiddRelease.NOT_EDITABLE_MESSAGE))
        return release

    def validate_revisions(self, revisions):
        # rows are deleted before the create, so only repeats within the list can clash.
        keys = [(r["country"].id, r["year"], r["cause"], r["category"]) for r in revisions]
        counts = {}
        for key in keys:
            counts[key] = counts.get(key, 0) + 1
        if any(count > 1 for count in counts.values()):
            raise serializers.ValidationError(
                [
                    (
                        {
                            "non_field_errors": [
                                gettext("Listed more than once: %s.")
                                % _revision_label(r["iso3"], r["year"], r["cause"], r["category"])
                            ]
                        }
                        if counts[key] > 1
                        else {}
                    )
                    for key, r in zip(keys, revisions)
                ]
            )
        return revisions

    def create(self, validated_data):
        release = validated_data["release"]
        release.revisions.all().delete()
        revisions = GiddReleaseRevision.objects.bulk_create(
            [
                GiddReleaseRevision(
                    release=release,
                    country=revision["country"],
                    year=revision["year"],
                    cause=revision["cause"],
                    category=revision["category"],
                )
                for revision in validated_data["revisions"]
            ]
        )
        release.record_revision_edit(self.context["request"].user, note=validated_data.get("revision_note"))
        return revisions
