import graphene
from django.db import transaction
from django.utils.translation import gettext

from apps.country.models import SaddPopulation
from utils.error_types import CustomErrorType, mutation_is_not_valid
from utils.mutation import generate_input_type_for_serializer
from utils.permissions import is_authenticated, permission_checker

from .models import StatusLog
from .schema import GiddReleaseMetadataType, GiddStatusLogType
from .serializers import ReleaseMetadataSerializer, StatusLogSerializer
from .tasks import update_gidd_data


class GiddUpdateData(graphene.Mutation):
    errors = graphene.List(graphene.NonNull(CustomErrorType))
    ok = graphene.Boolean()
    result = graphene.Field(GiddStatusLogType)

    @staticmethod
    @is_authenticated()
    @permission_checker(["gidd.update_gidd_data_gidd"])
    def mutate(root, info):
        user = info.context.user
        # Check if any pending updates
        if StatusLog.has_active_run():
            return GiddUpdateData(
                errors=[
                    dict(
                        field="nonFieldErrors",
                        messages=gettext(
                            "Generating GIDD data in background, you can re-generate once generation will complete"
                        ),
                    )
                ],
                ok=False,
            )

        # Without any population, a publish empties the age and sex estimates of every country.
        if not SaddPopulation.objects.filter(is_active=True).exists():
            return GiddUpdateData(
                errors=[
                    dict(
                        field="nonFieldErrors",
                        messages=gettext("There is no SADD population data. Upload it before you update the GIDD data."),
                    )
                ],
                ok=False,
            )

        serializer = StatusLogSerializer(data=dict(triggered_by=user.id))
        if errors := mutation_is_not_valid(serializer):
            return GiddUpdateData(errors=errors, ok=False)
        instance = serializer.save()
        # Update date in background
        transaction.on_commit(lambda: update_gidd_data.delay(log_id=instance.id))
        return GiddUpdateData(result=instance, errors=None, ok=True)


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


class Mutation(object):
    gidd_update_data = GiddUpdateData.Field()
    gidd_update_release_meta_data = GiddUpdateReleaseMetaData.Field()
