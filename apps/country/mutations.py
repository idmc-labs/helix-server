import codecs
import csv
import math
from collections import Counter, defaultdict

import graphene
from django.conf import settings
from django.db import transaction
from django.template.defaultfilters import filesizeformat
from django.utils import timezone
from graphene_file_upload.scalars import Upload
from requests.structures import CaseInsensitiveDict

from apps.contrib.models import ExcelDownload
from apps.contrib.mutations import ExportBaseMutation
from apps.country.filters import (
    CountryFilterDataInputType,
    HouseholdSizeFilterDataTypeInputType,
    MonitoringSubRegionFilterDataInputType,
    SaddPopulationFilterDataInputType,
)
from apps.country.models import Country, HouseholdSize, SaddPopulation
from apps.country.schema import (
    ContextualAnalysisType,
    CountryHouseholdSizeType,
    SummaryType,
)
from apps.country.serializers import (
    ContextualAnalysisSerializer,
    HouseholdSizeSerializer,
    SummarySerializer,
)
from apps.crisis.enums import CrisisTypeGrapheneEnum
from utils.error_types import CustomErrorType, mutation_is_not_valid
from utils.permissions import is_authenticated, permission_checker

# ---------------------------------------------------------------------------
# WPP population import helpers
# ---------------------------------------------------------------------------

_WPP_FILE_NAME = "WPP2024_Population1JanuaryBySingleAgeSex_Medium"
_REQUIRED_WPP_COLUMNS = frozenset(
    {"ISO3_code", "Time", "MidPeriod", "Variant", "LocTypeName", "AgeGrp", "PopMale", "PopFemale", "PopTotal"}
)
_WPP_LOCATION_TYPE = "Country/Area"
_MAX_POPULATION = 2**31 - 1  # The largest GraphQL integer

_AGE_TO_BAND = {age: band for band, ages in SaddPopulation.AGE_BANDS.items() for age in ages}

# (suffix in accum dict, Sex enum value)
_SEX_MAP = [
    ("male", SaddPopulation.Sex.MALE),
    ("female", SaddPopulation.Sex.FEMALE),
    ("total", SaddPopulation.Sex.BOTH),
]


def _file_error(message):
    return [{"field": "file", "messages": message}]


def _parse_population(value):
    """A WPP population, in thousands."""
    population = float(value)
    if not 0 <= population < math.inf:
        raise ValueError(f"Invalid population: {value}")
    return population


def _parse_wpp_file(file):
    """Stream a WPP CSV and sum its single ages into one entry per (iso3, year).

    Any invalid row rejects the whole file.

    Returns (errors, aggregated_rows). Each aggregated row has the keys iso3, year and
    '{band}_{male|female|total}', with populations in thousands, as in the file.
    """
    file.seek(0)

    accum = defaultdict(
        lambda: {f"{band}_{suffix}": 0.0 for band in SaddPopulation.AGE_BAND_FIELDS for suffix, _ in _SEX_MAP}
    )
    seen = set()

    # Decoding is lazy, so an encoding error is raised while the rows are read.
    try:
        reader = csv.DictReader(codecs.iterdecode(file, "utf-8-sig"), strict=True)

        missing = _REQUIRED_WPP_COLUMNS - set(reader.fieldnames or [])
        if missing:
            return _file_error(f"The file does not have these columns: {', '.join(sorted(missing))}."), None

        for row in reader:
            if None in row.values():
                raise ValueError("Incomplete row")
            if row["LocTypeName"] != _WPP_LOCATION_TYPE:
                continue
            # Other WPP files have the same columns, with another variant or a mid-year date.
            if row["Variant"] != "Medium" or float(row["MidPeriod"]) != int(row["Time"]):
                raise ValueError("Not the 1 January medium variant")

            iso3 = row["ISO3_code"].strip().upper()
            year = int(row["Time"]) - 1  # The population of 1 January matches the IDPs at the end of the year before

            age_group = row["AgeGrp"].strip()
            age = 100 if age_group == "100+" else int(age_group)
            key = (iso3, year, age)
            if key in seen:
                raise ValueError("Repeated row")
            seen.add(key)

            band = _AGE_TO_BAND[age]
            for column, suffix in (("PopMale", "male"), ("PopFemale", "female"), ("PopTotal", "total")):
                accum[(iso3, year)][f"{band}_{suffix}"] += _parse_population(row[column])

        for sums in accum.values():
            for suffix, _ in _SEX_MAP:
                if sum(sums[f"{band}_{suffix}"] for band in SaddPopulation.AGE_BAND_FIELDS) * 1000 > _MAX_POPULATION:
                    raise ValueError("Population too large")
    except UnicodeDecodeError:
        return _file_error("Helix cannot read this file. Save it as a CSV file (UTF-8) and try again."), None
    except (ValueError, TypeError, KeyError, csv.Error):
        return (
            _file_error(
                "This is not the correct file, or some rows are wrong, repeated or not complete. "
                f"Use the UN file {_WPP_FILE_NAME}, and do not change its values."
            ),
            None,
        )

    age_counts = Counter((iso3, year) for iso3, year, _ in seen)
    for (iso3, year), age_count in age_counts.items():
        if age_count < len(_AGE_TO_BAND):
            return _file_error(f"Some ages are missing for {iso3} in {year + 1}. The file must have all ages."), None

    return [], [{"iso3": iso3, "year": year, **sums} for (iso3, year), sums in accum.items()]


@transaction.atomic
def _apply_wpp_rows(aggregated_rows, user, allow_delete):
    """Replace the population of every year in the file.

    A changed row is archived and created again, and an active row that the file does not have is archived.
    Returns the number of rows by change, all 0 when no row matches a Helix country. Without allow_delete, an upload
    that archives a row without creating it again changes nothing, and only the missing countries and years are returned.
    """
    # Uploads run one at a time, so that two of them do not add the same active row.
    list(Country.objects.select_for_update().order_by("pk").values_list("pk", flat=True))

    iso3_to_country = CaseInsensitiveDict({c.iso3: c for c in Country.objects.filter(iso3__isnull=False)})
    matched_rows = [(iso3_to_country[row["iso3"]], row) for row in aggregated_rows if row["iso3"] in iso3_to_country]

    years = {row["year"] for _, row in matched_rows}
    active_index = {
        (row.country_id, row.year, row.sex): row for row in SaddPopulation.objects.filter(is_active=True, year__in=years)
    }

    file_keys = {(country.id, row["year"]) for country, row in matched_rows}
    missing_keys = {(country_id, year) for country_id, year, _ in active_index} - file_keys
    if missing_keys and not allow_delete:
        return dict(
            missing_country_count=len({country_id for country_id, _ in missing_keys}),
            missing_years=sorted({year for _, year in missing_keys}),
        )

    now = timezone.now()
    updated_ids = []
    to_create = []
    unchanged_count = 0

    for country, agg in matched_rows:
        year = agg["year"]

        for suffix, sex_enum in _SEX_MAP:
            # WPP values are in thousands; convert to actual integer population count.
            values = {band: round(agg[f"{band}_{suffix}"] * 1000) for band in SaddPopulation.AGE_BAND_FIELDS}

            key = (country.id, year, sex_enum)
            existing = active_index.pop(key, None)

            if existing is not None:
                if all(getattr(existing, band) == value for band, value in values.items()):
                    unchanged_count += 1
                    continue
                updated_ids.append(existing.id)

            to_create.append(
                SaddPopulation(
                    country=country,
                    year=year,
                    sex=sex_enum,
                    is_active=True,
                    created_by=user,
                    last_modified_by=user,
                    **values,
                )
            )

    # The rows left in the index are not in the file.
    deleted_ids = [row.id for row in active_index.values()]
    if updated_ids or deleted_ids:
        SaddPopulation.objects.filter(id__in=updated_ids + deleted_ids).update(
            is_active=False,
            last_modified_by=user,
            modified_at=now,
        )

    if to_create:
        SaddPopulation.objects.bulk_create(to_create)

    return dict(
        created_count=len(to_create) - len(updated_ids),
        updated_count=len(updated_ids),
        deleted_count=len(deleted_ids),
        unchanged_count=unchanged_count,
    )


class SummaryCreateInputType(graphene.InputObjectType):
    """
    Crisis Create InputType
    """

    summary = graphene.String(required=True)
    country = graphene.ID(required=True)


class ContextualAnalysisCreateInputType(graphene.InputObjectType):
    """
    Crisis Create InputType
    """

    update = graphene.String(required=True)
    country = graphene.ID(required=True)
    publish_date = graphene.Date()
    crisis_type = graphene.NonNull(CrisisTypeGrapheneEnum)


class HouseholdSizeCreateInputType(graphene.InputObjectType):
    """
    Household Size Create InputType
    """

    country = graphene.ID(required=True)
    year = graphene.Int(required=True)
    size = graphene.Float(required=True)
    data_source_category = graphene.String(required=True)
    source = graphene.String(required=True)
    source_link = graphene.String()
    notes = graphene.String()
    reference_date = graphene.Date()


class CreateSummary(graphene.Mutation):
    class Arguments:
        data = SummaryCreateInputType(required=True)

    errors = graphene.List(graphene.NonNull(CustomErrorType))
    ok = graphene.Boolean()
    result = graphene.Field(SummaryType)

    @staticmethod
    @permission_checker(["country.add_summary"])
    def mutate(root, info, data):
        serializer = SummarySerializer(data=data, context={"request": info.context.request})
        if errors := mutation_is_not_valid(serializer):
            return CreateSummary(errors=errors, ok=False)
        instance = serializer.save()
        return CreateSummary(result=instance, errors=None, ok=True)


class CreateContextualAnalysis(graphene.Mutation):
    class Arguments:
        data = ContextualAnalysisCreateInputType(required=True)

    errors = graphene.List(graphene.NonNull(CustomErrorType))
    ok = graphene.Boolean()
    result = graphene.Field(ContextualAnalysisType)

    @staticmethod
    @permission_checker(["country.add_contextualanalysis"])
    def mutate(root, info, data):
        serializer = ContextualAnalysisSerializer(data=data, context={"request": info.context.request})
        if errors := mutation_is_not_valid(serializer):
            return CreateContextualAnalysis(errors=errors, ok=False)
        instance = serializer.save()
        return CreateContextualAnalysis(result=instance, errors=None, ok=True)


class CreateHouseholdSize(graphene.Mutation):
    class Arguments:
        data = HouseholdSizeCreateInputType(required=True)

    errors = graphene.List(graphene.NonNull(CustomErrorType))
    ok = graphene.Boolean()
    result = graphene.Field(CountryHouseholdSizeType)

    @staticmethod
    @permission_checker(["country.add_householdsize"])
    def mutate(root, info, data):
        serializer = HouseholdSizeSerializer(data=data, context={"request": info.context.request})
        if errors := mutation_is_not_valid(serializer):
            return CreateHouseholdSize(errors=errors, ok=False)
        instance = serializer.save()
        return CreateHouseholdSize(result=instance, errors=None, ok=True)


class CarryOverHouseholdSize(graphene.Mutation):
    errors = graphene.List(graphene.NonNull(CustomErrorType))
    ok = graphene.Boolean()
    source_year = graphene.Int()
    target_year = graphene.Int()
    total_count = graphene.Int()

    @staticmethod
    @permission_checker(["country.add_householdsize"])
    def mutate(root, info):
        try:
            instances = HouseholdSize.carry_over(user=info.context.user)
        except HouseholdSize.CarryOverRefused as e:
            return CarryOverHouseholdSize(errors=[dict(field="nonFieldErrors", messages=str(e))], ok=False)
        target_year = instances[0].year
        return CarryOverHouseholdSize(
            ok=True,
            source_year=target_year - 1,
            target_year=target_year,
            total_count=len(instances),
        )


class ExportCountries(ExportBaseMutation):
    class Arguments(ExportBaseMutation.Arguments):
        filters = CountryFilterDataInputType(required=True)

    DOWNLOAD_TYPE = ExcelDownload.DOWNLOAD_TYPES.COUNTRY


class ExportMonitoringSubRegions(ExportBaseMutation):
    class Arguments(ExportBaseMutation.Arguments):
        filters = MonitoringSubRegionFilterDataInputType(required=True)

    DOWNLOAD_TYPE = ExcelDownload.DOWNLOAD_TYPES.MONITORING_SUB_REGION


class ExportHouseholdSize(ExportBaseMutation):
    class Arguments(ExportBaseMutation.Arguments):
        filters = HouseholdSizeFilterDataTypeInputType(required=True)

    DOWNLOAD_TYPE = ExcelDownload.DOWNLOAD_TYPES.AHHS


class ExportSaddPopulation(ExportBaseMutation):
    class Arguments(ExportBaseMutation.Arguments):
        filters = SaddPopulationFilterDataInputType(required=True)

    DOWNLOAD_TYPE = ExcelDownload.DOWNLOAD_TYPES.SADD_POPULATION


class SaddUploadPopulation(graphene.Mutation):
    class Arguments:
        file = Upload(required=True)
        allow_delete = graphene.Boolean(
            description="Delete the data of the countries that are missing from the file, for the years in the file"
        )

    errors = graphene.List(graphene.NonNull(CustomErrorType))
    ok = graphene.Boolean()
    # Set when the file misses countries that have data, and allow_delete is not true. Nothing is saved then.
    missing_country_count = graphene.Int()
    missing_years = graphene.List(graphene.NonNull(graphene.Int))
    # A row is the population of one country, year and sex
    created_count = graphene.Int()
    updated_count = graphene.Int()
    deleted_count = graphene.Int()
    unchanged_count = graphene.Int()

    @staticmethod
    @is_authenticated()
    @permission_checker(["country.upload_sadd_population"])
    def mutate(root, info, file, allow_delete=False):
        # Only UTF-8 .csv files are accepted. The extension guard rejects an obviously
        # wrong file (e.g. a .pdf) up front with a clear message; a binary file renamed
        # to .csv still gets caught by the UTF-8 decode in _parse_wpp_file.
        if not (file.name or "").lower().endswith(".csv"):
            return SaddUploadPopulation(
                errors=[{"field": "file", "messages": "This is not a CSV file. Choose a file that ends with .csv."}],
                ok=False,
            )

        max_size = settings.SADD_WPP_MAX_FILE_SIZE
        if file.size > max_size:
            return SaddUploadPopulation(
                errors=[
                    {
                        "field": "file",
                        "messages": (
                            f"The file is too large ({filesizeformat(file.size)}). "
                            f"The largest size is {filesizeformat(max_size)}."
                        ),
                    }
                ],
                ok=False,
            )

        errors, aggregated_rows = _parse_wpp_file(file)
        if errors:
            return SaddUploadPopulation(errors=errors, ok=False)

        counts = _apply_wpp_rows(aggregated_rows, user=info.context.user, allow_delete=allow_delete)
        if "missing_years" in counts:
            return SaddUploadPopulation(ok=False, **counts)
        if not any(counts.values()):
            return SaddUploadPopulation(errors=_file_error("The file has no countries that are in Helix."), ok=False)
        return SaddUploadPopulation(errors=None, ok=True, **counts)


class Mutation:
    create_summary = CreateSummary.Field()
    create_contextual_analysis = CreateContextualAnalysis.Field()
    create_household_size = CreateHouseholdSize.Field()
    carry_over_household_size = CarryOverHouseholdSize.Field()
    export_countries = ExportCountries.Field()
    export_monitoring_sub_regions = ExportMonitoringSubRegions.Field()
    export_household_size = ExportHouseholdSize.Field()
    export_sadd_population = ExportSaddPopulation.Field()
    sadd_upload_population = SaddUploadPopulation.Field(
        description=(
            f"Upload the UN population file {_WPP_FILE_NAME}, or a part of it. The file must have every country for "
            "each of its years, and replaces all values of those years. A country that it does not have is archived, "
            "but only with allowDelete."
        )
    )
