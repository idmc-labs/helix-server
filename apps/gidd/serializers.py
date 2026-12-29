from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from apps.common.utils import get_enum_label
from apps.contrib.commons import DATE_ACCURACY
from apps.country.models import Country
from apps.crisis.models import Crisis
from apps.entry.models import Figure, FigureLocation
from apps.event.models import EventCode
from utils.common import round_and_remove_zero

from .models import (
    GiddDisplacement,
    GiddEventDisplacement,
    GiddFigure,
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


NULLABLE_STRING = {"type": "string", "nullable": True}


class DisaggregationSerializer(serializers.ModelSerializer):
    # Every GIDD publish assigns new primary keys, so the list publishes the figure ID instead.
    id = serializers.IntegerField(
        source="figure_raw_id",
        allow_null=True,
        help_text="The figure identifier the disaggregation exports publish as 'ID'.",
    )
    iso3 = serializers.CharField(
        help_text="Represents the ISO 3166-1 alpha-3 code. The code 'AB9' is assigned to the Abyei Area."
    )
    year = serializers.IntegerField(help_text="Indicates the year for which displacement data are reported.")

    cause_name = serializers.SerializerMethodField(help_text="The figure cause label, e.g. Conflict or Disaster.")
    category_name = serializers.SerializerMethodField(help_text="The figure category label.")
    unit_name = serializers.SerializerMethodField(help_text="The figure unit label.")
    start_date_accuracy_name = serializers.SerializerMethodField()
    end_date_accuracy_name = serializers.SerializerMethodField()
    stock_date_accuracy_name = serializers.SerializerMethodField()
    displacement_occurred_name = serializers.SerializerMethodField()

    hazard_category = serializers.CharField(source="disaster_category_name", allow_null=True)
    hazard_sub_category = serializers.CharField(source="disaster_sub_category_name", allow_null=True)
    hazard_type = serializers.CharField(source="disaster_type_name", allow_null=True)
    hazard_sub_type = serializers.CharField(source="disaster_sub_type_name", allow_null=True)
    violence_type = serializers.CharField(source="violence_name", allow_null=True)
    other_event_sub_type = serializers.CharField(source="other_sub_type_name", allow_null=True)

    locations_accuracy_name = serializers.SerializerMethodField()
    locations_type_name = serializers.SerializerMethodField()
    locations_pcode_accuracy_name = serializers.SerializerMethodField()

    event_id = serializers.IntegerField(source="gidd_event.event_raw_id", allow_null=True)
    event_name = serializers.CharField(source="gidd_event.name", allow_null=True)
    event_cause = serializers.IntegerField(source="gidd_event.cause", allow_null=True)
    event_cause_name = serializers.SerializerMethodField()
    event_main_trigger = serializers.CharField(read_only=True, allow_null=True)
    event_start_date = serializers.DateField(source="gidd_event.start_date", allow_null=True)
    event_end_date = serializers.DateField(source="gidd_event.end_date", allow_null=True)
    event_start_date_accuracy_name = serializers.SerializerMethodField()
    event_end_date_accuracy_name = serializers.SerializerMethodField()
    event_codes = serializers.SerializerMethodField(
        help_text="Event codes for this figure's country, each as a pair: the code and its type."
    )

    @staticmethod
    def _labels(members, values):
        return [get_enum_label(members.get(value)) if value is not None else None for value in (values or [])]

    @extend_schema_field(NULLABLE_STRING)
    def get_cause_name(self, obj):
        return get_enum_label(Crisis.CRISIS_TYPE.get(obj.cause)) if obj.cause is not None else None

    @extend_schema_field(NULLABLE_STRING)
    def get_category_name(self, obj):
        return get_enum_label(Figure.FIGURE_CATEGORY_TYPES.get(obj.category)) if obj.category is not None else None

    @extend_schema_field(NULLABLE_STRING)
    def get_unit_name(self, obj):
        return get_enum_label(Figure.UNIT.get(obj.unit)) if obj.unit is not None else None

    @extend_schema_field(NULLABLE_STRING)
    def get_start_date_accuracy_name(self, obj):
        return get_enum_label(DATE_ACCURACY.get(obj.start_date_accuracy)) if obj.start_date_accuracy is not None else None

    @extend_schema_field(NULLABLE_STRING)
    def get_end_date_accuracy_name(self, obj):
        return get_enum_label(DATE_ACCURACY.get(obj.end_date_accuracy)) if obj.end_date_accuracy is not None else None

    @extend_schema_field(NULLABLE_STRING)
    def get_stock_date_accuracy_name(self, obj):
        return get_enum_label(DATE_ACCURACY.get(obj.stock_date_accuracy)) if obj.stock_date_accuracy is not None else None

    @extend_schema_field(NULLABLE_STRING)
    def get_displacement_occurred_name(self, obj):
        if obj.displacement_occurred is None:
            return None
        return get_enum_label(Figure.DISPLACEMENT_OCCURRED.get(obj.displacement_occurred))

    @extend_schema_field({"type": "array", "items": {"type": "string", "nullable": True}})
    def get_locations_accuracy_name(self, obj):
        return self._labels(FigureLocation.ACCURACY, obj.locations_accuracy)

    @extend_schema_field({"type": "array", "items": {"type": "string", "nullable": True}})
    def get_locations_type_name(self, obj):
        return self._labels(FigureLocation.IDENTIFIER, obj.locations_type)

    @extend_schema_field({"type": "array", "items": {"type": "string", "nullable": True}})
    def get_locations_pcode_accuracy_name(self, obj):
        return self._labels(FigureLocation.PCODE_ACCURACY, obj.locations_pcode_accuracy)

    @extend_schema_field(NULLABLE_STRING)
    def get_event_cause_name(self, obj):
        cause = obj.gidd_event.cause
        return get_enum_label(Crisis.CRISIS_TYPE.get(cause)) if cause is not None else None

    @extend_schema_field(NULLABLE_STRING)
    def get_event_start_date_accuracy_name(self, obj):
        accuracy = obj.gidd_event.start_date_accuracy
        return get_enum_label(DATE_ACCURACY.get(accuracy)) if accuracy is not None else None

    @extend_schema_field(NULLABLE_STRING)
    def get_event_end_date_accuracy_name(self, obj):
        accuracy = obj.gidd_event.end_date_accuracy
        return get_enum_label(DATE_ACCURACY.get(accuracy)) if accuracy is not None else None

    @extend_schema_field(
        {
            "type": "array",
            "items": {"type": "array", "items": {"type": "string"}, "minItems": 2, "maxItems": 2},
            "example": [["2025-9122-SOM", "Glide Number"]],
        }
    )
    def get_event_codes(self, obj):
        event = obj.gidd_event
        return [
            [code, get_enum_label(EventCode.EVENT_CODE_TYPE.get(int(code_type)))]
            for code, code_type, code_iso3 in zip(
                event.event_codes or [], event.event_codes_type or [], event.event_codes_iso3 or []
            )
            if code_iso3 == obj.iso3
        ]

    class Meta:
        model = GiddFigure
        fields = (
            "id",
            "iso3",
            "country_name",
            "geographical_region_name",
            "cause",
            "cause_name",
            "year",
            "category",
            "category_name",
            "unit",
            "unit_name",
            "reported",
            "household_size",
            "total_figures",
            "hazard_category",
            "hazard_sub_category",
            "hazard_type",
            "hazard_sub_type",
            "violence_type",
            "other_event_sub_type",
            "start_date",
            "start_date_accuracy",
            "start_date_accuracy_name",
            "end_date",
            "end_date_accuracy",
            "end_date_accuracy_name",
            "stock_date",
            "stock_date_accuracy",
            "stock_date_accuracy_name",
            "stock_reporting_date",
            "publishers",
            "sources",
            "sources_type",
            "sources_sub_type",
            "is_housing_destruction",
            "displacement_occurred",
            "displacement_occurred_name",
            "locations_coordinates",
            "locations_names",
            "locations_accuracy",
            "locations_accuracy_name",
            "locations_type",
            "locations_type_name",
            "locations_pcode",
            "locations_pcode_accuracy",
            "locations_pcode_accuracy_name",
            "locations_pcode_source",
            "event_id",
            "event_name",
            "event_cause",
            "event_cause_name",
            "event_main_trigger",
            "event_start_date",
            "event_end_date",
            "event_start_date_accuracy_name",
            "event_end_date_accuracy_name",
            "event_codes",
        )


class StatusLogSerializer(serializers.ModelSerializer):
    class Meta:
        model = StatusLog
        fields = ("id", "triggered_by", "triggered_at", "completed_at", "status")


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
