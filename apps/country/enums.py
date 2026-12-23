import graphene
from django_enumfield import enum

from apps.country.models import HouseholdSize, SaddPopulation
from utils.enums import enum_description


class SaddPopulationStatus(enum.Enum):
    """Archive status to filter SADD population history by. Not a database field."""

    ACTIVE = 0
    ARCHIVED = 1
    ALL = 2

    __labels__ = {
        ACTIVE: "Active",
        ARCHIVED: "Archived",
        ALL: "All",
    }


HouseholdSizeGapFillingMethodEnum = graphene.Enum.from_enum(HouseholdSize.GAP_FILLING_METHOD, description=enum_description)
SaddPopulationSexEnum = graphene.Enum.from_enum(SaddPopulation.Sex, description=enum_description)
SaddPopulationStatusEnum = graphene.Enum.from_enum(SaddPopulationStatus, description=enum_description)

enum_map = dict(
    GAP_FILLING_METHOD=HouseholdSizeGapFillingMethodEnum,
    SADD_POPULATION_SEX=SaddPopulationSexEnum,
    SADD_POPULATION_STATUS=SaddPopulationStatusEnum,
)
