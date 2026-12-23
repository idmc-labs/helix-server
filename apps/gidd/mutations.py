import graphene
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.utils.translation import gettext

from apps.contrib.models import ExcelDownload
from apps.contrib.mutations import ExportBaseMutation
from utils.error_types import CustomErrorType, mutation_is_not_valid
from utils.mutation import BulkUpdateMutation, generate_input_type_for_serializer
from utils.permissions import PERMISSION_DENIED_MESSAGE, is_authenticated, permission_checker

from .filters import UpdatedDisplacementExportFilterDataInputType
from .models import GiddRelease, GiddReleaseRevision
from .schema import GiddReleaseMetadataType, GiddReleaseRevisionType, GiddReleaseType, GiddStatusLogType
from .serializers import (
    GiddReleaseRevisionSerializer,
    GiddReleaseRevisionsSaveSerializer,
    GiddReleaseSerializer,
    GiddReleaseUpdateSerializer,
    ReleaseMetadataSerializer,
)
from .tasks import GiddRunRefused, start_gidd_update_run


class GiddUpdateData(graphene.Mutation):
    class Arguments:
        release_id = graphene.ID(required=True)

    errors = graphene.List(graphene.NonNull(CustomErrorType))
    ok = graphene.Boolean()
    result = graphene.Field(GiddStatusLogType)

    @staticmethod
    @is_authenticated()
    @permission_checker(["gidd.update_gidd_data_gidd"])
    def mutate(root, info, release_id):
        try:
            instance = start_gidd_update_run(
                release_id=release_id,
                user=info.context.user,
            )
        except GiddRunRefused as e:
            return GiddUpdateData(
                errors=[dict(field="nonFieldErrors", messages=str(e))],
                ok=False,
            )

        return GiddUpdateData(result=instance, ok=True)


GiddReleaseMetadataInputType = generate_input_type_for_serializer(
    "ReleaseMetadataInputType",
    ReleaseMetadataSerializer,
)


class GiddUpdateReleaseMetaData(graphene.Mutation):
    class Arguments:
        data = GiddReleaseMetadataInputType(required=True)

    errors = graphene.List(graphene.NonNull(CustomErrorType))
    ok = graphene.Boolean()
    result = graphene.Field(GiddReleaseMetadataType)

    @staticmethod
    @is_authenticated()
    @permission_checker(["gidd.update_release_meta_data_gidd"])
    def mutate(root, info, data):
        serializer = ReleaseMetadataSerializer(data=data, context={"request": info.context.request})
        if errors := mutation_is_not_valid(serializer):
            return GiddUpdateReleaseMetaData(errors=errors, ok=False)
        instance = serializer.save()
        # No regeneration: the release metadata is a filter applied over already-generated
        # data, and nothing in the generation path reads it. The saved row is the active one
        # immediately, which is why it is edited after a release has been generated and its
        # status log recorded, not before.
        return GiddUpdateReleaseMetaData(result=instance, errors=None, ok=True)


# GIDD Release

GiddReleaseCreateInputType = generate_input_type_for_serializer(
    "GiddReleaseCreateInputType",
    GiddReleaseSerializer,
)

GiddReleaseUpdateInputType = generate_input_type_for_serializer(
    "GiddReleaseUpdateInputType",
    GiddReleaseUpdateSerializer,
)


class CreateGiddRelease(graphene.Mutation):
    class Arguments:
        data = GiddReleaseCreateInputType(required=True)

    errors = graphene.List(graphene.NonNull(CustomErrorType))
    ok = graphene.Boolean()
    result = graphene.Field(GiddReleaseType)

    @staticmethod
    @is_authenticated()
    @permission_checker(["gidd.manage_release_gidd"])
    def mutate(root, info, data):
        serializer = GiddReleaseSerializer(data=data, context={"request": info.context.request})
        if errors := mutation_is_not_valid(serializer):
            return CreateGiddRelease(errors=errors, ok=False)
        instance = serializer.save()
        return CreateGiddRelease(result=instance, errors=None, ok=True)


class UpdateGiddRelease(graphene.Mutation):
    class Arguments:
        data = GiddReleaseUpdateInputType(required=True)

    errors = graphene.List(graphene.NonNull(CustomErrorType))
    ok = graphene.Boolean()
    result = graphene.Field(GiddReleaseType)

    @staticmethod
    @is_authenticated()
    @permission_checker(["gidd.manage_release_gidd"])
    def mutate(root, info, data):
        # A plain save: publishing is a separate action (GiddUpdateData).
        with transaction.atomic():
            instance = GiddRelease.objects.select_for_update().filter(id=data["id"]).first()
            if instance is None:
                return UpdateGiddRelease(
                    errors=[dict(field="nonFieldErrors", messages=gettext("GIDD release does not exist."))],
                    ok=False,
                )
            if not instance.can_edit_metadata():
                return UpdateGiddRelease(
                    errors=[dict(field="nonFieldErrors", messages=str(GiddRelease.NOT_EDITABLE_MESSAGE))],
                    ok=False,
                )
            serializer = GiddReleaseUpdateSerializer(
                instance=instance,
                data=data,
                partial=True,
                context={"request": info.context.request},
            )
            if errors := mutation_is_not_valid(serializer):
                return UpdateGiddRelease(errors=errors, ok=False)
            instance = serializer.save()
        return UpdateGiddRelease(result=instance, errors=None, ok=True)


GiddReleaseRevisionInputType = generate_input_type_for_serializer(
    "GiddReleaseRevisionInputType",
    GiddReleaseRevisionSerializer,
)


class SaveGiddReleaseRevisions(BulkUpdateMutation):
    """A release's whole revision table (add, edit and delete in one save).

    Unlike BulkUpdateMutation.mutate (row by row, partial success), every row is validated first and
    nothing is written unless all pass; then the release's rows are replaced (delete all, bulk create).
    """

    class Arguments:
        release_id = graphene.ID(required=True)
        items = graphene.List(graphene.NonNull(GiddReleaseRevisionInputType), required=True)

    model = GiddReleaseRevision
    serializer_class = GiddReleaseRevisionsSaveSerializer
    permissions = ["gidd.manage_release_gidd"]

    ok = graphene.Boolean()
    result = graphene.List(graphene.NonNull(GiddReleaseRevisionType))
    # The rows the save replaced (ids kept, so a client can drop them).
    deleted_result = graphene.List(graphene.NonNull(GiddReleaseRevisionType))

    @staticmethod
    def get_queryset():
        return GiddReleaseRevision.objects.all()

    @classmethod
    def mutate(cls, _, info, release_id, items):
        if not info.context.user.has_perms(cls.permissions):
            raise PermissionDenied(gettext(PERMISSION_DENIED_MESSAGE))
        with transaction.atomic():
            serializer = cls.serializer_class(
                data={"release": release_id, "revisions": items},
                context={"request": info.context.request},
            )
            if errors := mutation_is_not_valid(serializer):
                return cls(errors=errors, ok=False)
            deleted = list(serializer.validated_data["release"].revisions.order_by("pk"))
            revisions = serializer.save()
        # TODO(A10.2.4): LIVE release only: clear + warm the GIDD export cache in the background.
        return cls(result=revisions, deleted_result=deleted, errors=None, ok=True)


class ExportGiddUpdatedDisplacements(ExportBaseMutation):
    """The numbers a release would publish, as a spreadsheet in the requester's downloads."""

    class Arguments(ExportBaseMutation.Arguments):
        filters = UpdatedDisplacementExportFilterDataInputType(required=True)

    DOWNLOAD_TYPE = ExcelDownload.DOWNLOAD_TYPES.GIDD_UPDATED_DISPLACEMENT

    @classmethod
    def mutate(cls, _, info, filters):
        if not info.context.user.is_authenticated:
            raise PermissionDenied(gettext(PERMISSION_DENIED_MESSAGE))
        return super().mutate(_, info, filters)


class Mutation(object):
    gidd_update_data = GiddUpdateData.Field()
    gidd_update_release_meta_data = GiddUpdateReleaseMetaData.Field()
    create_gidd_release = CreateGiddRelease.Field()
    update_gidd_release = UpdateGiddRelease.Field()
    save_gidd_release_revisions = SaveGiddReleaseRevisions.Field()
    export_gidd_updated_displacements = ExportGiddUpdatedDisplacements.Field()
