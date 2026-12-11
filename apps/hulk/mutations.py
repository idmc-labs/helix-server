import graphene
from django.core.exceptions import PermissionDenied
from django.utils.translation import gettext
from graphene_file_upload.scalars import Upload
from rest_framework import serializers

from utils.error_types import CustomErrorType, mutation_is_not_valid, serializer_error_to_error_types
from utils.permissions import (
    PERMISSION_DENIED_MESSAGE,
    is_authenticated,
    permission_checker,
)

from .bulk.edit import BULK_EDIT_ACTIONS
from .enums import HulkBulkEditTriggerActionEnum, HulkBulkImportDatasetImportTypeEnum
from .schema import HulkBulkImportType
from .serializers import HulkBulkEditSerializer, HulkBulkImportSerializer


def _save(serializer: serializers.Serializer):
    """
    (instance, None) on success; (None, errors) when ``save()`` refuses the run, e.g. another
    run took the single-active-import lock after validation.
    """
    try:
        return serializer.save(), None
    except serializers.ValidationError as e:
        errors = serializer_error_to_error_types(serializers.as_serializer_error(e), serializer.initial_data)
        return None, [dict(each) for each in errors]


class HulkBulkImportDatasetCreateInputType(graphene.InputObjectType):
    import_type = graphene.Field(HulkBulkImportDatasetImportTypeEnum, required=True)
    import_file = Upload(required=True)


class HulkBulkImportCreateInputType(graphene.InputObjectType):
    name = graphene.String()
    datasets = graphene.List(graphene.NonNull(HulkBulkImportDatasetCreateInputType), required=True)


class TriggerHulkBulkImport(graphene.Mutation):
    class Arguments:
        data = HulkBulkImportCreateInputType(required=True)

    errors = graphene.List(graphene.NonNull(CustomErrorType))
    ok = graphene.Boolean()
    result = graphene.Field(HulkBulkImportType)

    @staticmethod
    @is_authenticated()
    @permission_checker(["hulk.trigger_hulkbulkimport"])
    def mutate(_, info, data):
        serializer = HulkBulkImportSerializer(
            data=data,
            context={"request": info.context.request},
        )
        if errors := mutation_is_not_valid(serializer):
            return TriggerHulkBulkImport(errors=errors, ok=False)
        instance, errors = _save(serializer)
        if errors:
            return TriggerHulkBulkImport(errors=errors, ok=False)
        return TriggerHulkBulkImport(result=instance, errors=None, ok=True)


class HulkBulkEditInputType(graphene.InputObjectType):
    name = graphene.String(required=True)
    trigger_action = graphene.Field(HulkBulkEditTriggerActionEnum, required=True)
    edit_file = Upload(required=True)


class TriggerHulkBulkEdit(graphene.Mutation):
    """Hawk's write-back of job results. The edit file is JSONL, parsed by the worker (apps.hulk.bulk.edit)."""

    class Arguments:
        data = HulkBulkEditInputType(required=True)

    errors = graphene.List(graphene.NonNull(CustomErrorType))
    ok = graphene.Boolean()
    result = graphene.Field(HulkBulkImportType)

    @staticmethod
    @is_authenticated()
    @permission_checker(["hulk.trigger_hulkbulkedit"])
    def mutate(_, info, data):
        permission = BULK_EDIT_ACTIONS[data["trigger_action"]].permission
        if not info.context.user.has_perm(permission):
            raise PermissionDenied(gettext(PERMISSION_DENIED_MESSAGE) + f" Missing permission: {permission}")
        serializer = HulkBulkEditSerializer(
            data=data,
            context={"request": info.context.request},
        )
        if errors := mutation_is_not_valid(serializer):
            return TriggerHulkBulkEdit(errors=errors, ok=False)
        instance, errors = _save(serializer)
        if errors:
            return TriggerHulkBulkEdit(errors=errors, ok=False)
        return TriggerHulkBulkEdit(result=instance, errors=None, ok=True)


class Mutation:
    trigger_hulk_bulk_import = TriggerHulkBulkImport.Field()
    trigger_hulk_bulk_edit = TriggerHulkBulkEdit.Field()
