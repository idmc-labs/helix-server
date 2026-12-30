from rest_framework import serializers

from apps.contrib.serializers import IntegerIDField, MetaInformationSerializerMixin, UpdateSerializerMixin
from apps.organization.models import Organization, OrganizationKind


class OrganizationKindSerializer(serializers.ModelSerializer, MetaInformationSerializerMixin):
    class Meta:
        model = OrganizationKind
        fields = "__all__"


class OrganizationKindUpdateSerializer(UpdateSerializerMixin, OrganizationKindSerializer):
    id = IntegerIDField(required=True)


class OrganizationSerializer(serializers.ModelSerializer, MetaInformationSerializerMixin):
    class Meta:
        model = Organization
        exclude = ("organization_kind",)
        extra_kwargs = {
            "countries": {"required": False},
            "methodology": {"required": True, "allow_blank": False},
            "category": {"required": True},
        }

    def validate(self, attrs):
        attrs = super().validate(attrs)
        # The kind is deprecated: it is filled once and never changed.
        sub_type = attrs.get("source_sub_type")
        if sub_type and not (self.instance and self.instance.organization_kind_id):
            attrs["organization_kind"] = sub_type.organization_kind
        return attrs


class OrganizationUpdateSerializer(UpdateSerializerMixin, OrganizationSerializer, MetaInformationSerializerMixin):
    id = IntegerIDField(required=True)
