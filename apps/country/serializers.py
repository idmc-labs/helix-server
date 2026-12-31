from rest_framework import serializers

from apps.contrib.serializers import MetaInformationSerializerMixin
from apps.country.models import ContextualAnalysis, HouseholdSize, Summary
from apps.users.models import User


class SummarySerializer(MetaInformationSerializerMixin, serializers.ModelSerializer):
    class Meta:
        model = Summary
        fields = "__all__"


class ContextualAnalysisSerializer(MetaInformationSerializerMixin, serializers.ModelSerializer):
    class Meta:
        model = ContextualAnalysis
        fields = "__all__"
        extra_kwargs = {"crisis_type": {"required": True}, "update": {"required": True}}


class HouseholdSizeSerializer(MetaInformationSerializerMixin, serializers.ModelSerializer):
    """
    Household size is never updated directly. If the country and year already have an active value,
    the old value is archived and a new active value is created (see HouseholdSize.replace_active).
    """

    class Meta:
        model = HouseholdSize
        fields = (
            "id",
            "country",
            "year",
            *HouseholdSize.DATA_FIELDS,
            "is_active",
            "created_at",
            "modified_at",
            "created_by",
            "last_modified_by",
        )
        # gap_filling_method is calculated in create(), so it is not taken from the input
        read_only_fields = ("is_active", "gap_filling_method")
        # replace_active archives the active value before inserting the new one, so the unique
        # constraint on active values must not refuse a correction here
        validators = []

    def create(self, validated_data):
        country = validated_data["country"]
        year = validated_data["year"]
        active_record = HouseholdSize.objects.filter(country=country, year=year, is_active=True).first()

        # The input is the whole value: a field that is not sent is stored as empty
        data = {field: validated_data.get(field) for field in HouseholdSize.DATA_FIELDS}

        # gap_filling_method is calculated from year and reference_date, same as update_ahhs
        reference_date = data.get("reference_date")
        if reference_date:
            data["gap_filling_method"] = HouseholdSize.calculate_gap_filling_method(year, reference_date.year)
        else:
            data["gap_filling_method"] = None

        # Same as update_ahhs, don't create a new value if nothing has changed
        if active_record and active_record.has_same_data(data):
            return active_record

        user = self.context["request"].user
        return HouseholdSize.replace_active(
            country=country,
            year=year,
            created_by=user,
            last_modified_by=user,
            **data,
        )


class HouseholdSizeCliImportSerializer(serializers.ModelSerializer):
    created_at = serializers.DateTimeField()
    modified_at = serializers.DateTimeField()
    created_by = serializers.PrimaryKeyRelatedField(queryset=User.objects.all())
    last_modified_by = serializers.PrimaryKeyRelatedField(queryset=User.objects.all())

    class Meta:
        model = HouseholdSize
        fields = "__all__"
        # Same as HouseholdSizeSerializer: replace_active archives the active value first
        validators = []
