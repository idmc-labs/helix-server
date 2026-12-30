import graphene
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.utils.translation import gettext
from graphene_file_upload.scalars import Upload

from apps.contrib.models import ExcelDownload
from apps.contrib.mutations import ExportBaseMutation
from utils.error_types import CustomErrorType, mutation_is_not_valid
from utils.mutation import generate_input_type_for_serializer
from utils.permissions import PERMISSION_DENIED_MESSAGE, is_authenticated, permission_checker

from .filters import UpdatedDisplacementExportFilterDataInputType
from .models import GiddRelease
from .revision_import import RevisionFileError, read_revision_rows
from .schema import GiddReleaseMetadataType, GiddReleaseRevisionType, GiddReleaseType, GiddStatusLogType
from .serializers import (
    GiddReleaseRevisionsSaveSerializer,
    GiddReleaseSerializer,
    GiddReleaseUpdateSerializer,
    ReleaseMetadataSerializer,
)
from .tasks import (
    GiddRunRefused,
    start_gidd_update_run,
    trigger_gidd_export_cache_refresh,
)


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
            # NOTE: The exports print this metadata but it is not in the cache key, so the files must be cleared.
            # A draft is not published in any export, so its edits refresh nothing.
            if instance.is_live:
                trigger_gidd_export_cache_refresh(clear=True)
        return UpdateGiddRelease(result=instance, errors=None, ok=True)


class SaveGiddReleaseRevisions(graphene.Mutation):
    """Replace a release's whole revision table with the rows of an uploaded .xlsx sheet."""

    class Arguments:
        release_id = graphene.ID(required=True)
        file = Upload(required=True)
        revision_note = graphene.String()

    errors = graphene.List(graphene.NonNull(CustomErrorType))
    ok = graphene.Boolean()
    result = graphene.List(graphene.NonNull(GiddReleaseRevisionType))
    # The rows the save replaced (ids kept, so a client can drop them).
    deleted_result = graphene.List(graphene.NonNull(GiddReleaseRevisionType))

    @staticmethod
    @is_authenticated()
    @permission_checker(["gidd.manage_release_gidd"])
    def mutate(root, info, release_id, file, revision_note=None):
        try:
            rows = read_revision_rows(file)
        except RevisionFileError as e:
            return SaveGiddReleaseRevisions(errors=[dict(field="file", messages=str(e))], ok=False)

        with transaction.atomic():
            serializer = GiddReleaseRevisionsSaveSerializer(
                data={"release": release_id, "revisions": rows, "revision_note": revision_note},
                context={"request": info.context.request},
            )
            if errors := mutation_is_not_valid(serializer):
                return SaveGiddReleaseRevisions(errors=errors, ok=False)
            deleted = list(serializer.validated_data["release"].revisions.order_by("pk"))
            revisions = serializer.save()
            # NOTE: Same rule as UpdateGiddRelease: only live release edits refresh the cache.
            if serializer.validated_data["release"].is_live:
                trigger_gidd_export_cache_refresh(clear=True)
        return SaveGiddReleaseRevisions(result=revisions, deleted_result=deleted, errors=None, ok=True)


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
