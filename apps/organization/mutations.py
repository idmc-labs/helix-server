import graphene
from django.utils.translation import gettext

from apps.contrib.models import ExcelDownload
from apps.contrib.mutations import ExportBaseMutation
from apps.organization.filters import OrganizationFilterDataInputType
from apps.organization.models import Organization
from apps.organization.schema import OrganizationType
from apps.organization.serializers import (
    OrganizationSerializer,
    OrganizationUpdateSerializer,
)
from utils.error_types import CustomErrorType, mutation_is_not_valid
from utils.mutation import generate_input_type_for_serializer
from utils.permissions import permission_checker

OrganizationCreateInputType = generate_input_type_for_serializer("OrganizationCreateInputType", OrganizationSerializer)

OrganizationUpdateInputType = generate_input_type_for_serializer("OrganizationUpdateInputType", OrganizationUpdateSerializer)


class CreateOrganization(graphene.Mutation):
    class Arguments:
        data = OrganizationCreateInputType(required=True)

    errors = graphene.List(graphene.NonNull(CustomErrorType))
    ok = graphene.Boolean()
    result = graphene.Field(OrganizationType)

    @staticmethod
    @permission_checker(["organization.add_organization"])
    def mutate(root, info, data):
        serializer = OrganizationSerializer(data=data, context={"request": info.context.request})
        if errors := mutation_is_not_valid(serializer):
            return CreateOrganization(errors=errors, ok=False)
        instance = serializer.save()
        return CreateOrganization(result=instance, errors=None, ok=True)


class UpdateOrganization(graphene.Mutation):
    class Arguments:
        data = OrganizationUpdateInputType(required=True)

    errors = graphene.List(graphene.NonNull(CustomErrorType))
    ok = graphene.Boolean()
    result = graphene.Field(OrganizationType)

    @staticmethod
    @permission_checker(["organization.change_organization"])
    def mutate(root, info, data):
        try:
            instance = Organization.objects.get(id=data["id"])
        except Organization.DoesNotExist:
            return UpdateOrganization(
                errors=[dict(field="nonFieldErrors", messages=gettext("Organization does not exist."))]
            )
        serializer = OrganizationSerializer(
            instance=instance, data=data, partial=True, context={"request": info.context.request}
        )
        if errors := mutation_is_not_valid(serializer):
            return UpdateOrganization(errors=errors, ok=False)
        instance = serializer.save()
        return UpdateOrganization(result=instance, errors=None, ok=True)


class DeleteOrganization(graphene.Mutation):
    class Arguments:
        id = graphene.ID(required=True)

    errors = graphene.List(graphene.NonNull(CustomErrorType))
    ok = graphene.Boolean()
    result = graphene.Field(OrganizationType)

    @staticmethod
    @permission_checker(["organization.delete_organization"])
    def mutate(root, info, id):
        try:
            instance = Organization.objects.get(id=id)
        except Organization.DoesNotExist:
            return DeleteOrganization(
                errors=[dict(field="nonFieldErrors", messages=gettext("Organization does not exist."))]
            )
        instance.delete()
        instance.id = id
        return DeleteOrganization(result=instance, errors=None, ok=True)


class ExportOrganizations(ExportBaseMutation):
    class Arguments(ExportBaseMutation.Arguments):
        filters = OrganizationFilterDataInputType(required=True)

    DOWNLOAD_TYPE = ExcelDownload.DOWNLOAD_TYPES.ORGANIZATION


class Mutation(object):
    create_organization = CreateOrganization.Field()
    update_organization = UpdateOrganization.Field()
    delete_organization = DeleteOrganization.Field()
    export_organizations = ExportOrganizations.Field()
