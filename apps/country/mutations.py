import codecs
import csv
from collections import defaultdict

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
)
from apps.country.models import Country, SaddPopulation
from apps.country.schema import ContextualAnalysisType, SummaryType
from apps.country.serializers import ContextualAnalysisSerializer, SummarySerializer
from apps.crisis.enums import CrisisTypeGrapheneEnum
from utils.error_types import CustomErrorType, mutation_is_not_valid
from utils.permissions import is_authenticated, permission_checker

# ---------------------------------------------------------------------------
# WPP population import helpers
# ---------------------------------------------------------------------------

_REQUIRED_WPP_COLUMNS = frozenset({"ISO3_code", "Time", "LocTypeName", "AgeGrp", "PopMale", "PopFemale", "PopTotal"})
_WPP_LOCATION_TYPE = "Country/Area"

# Map single-year age integer to the age-band field name.
_AGE_TO_BAND: dict = {}
for _a in range(0, 5):
    _AGE_TO_BAND[_a] = "zero_to_four"
for _a in range(5, 12):
    _AGE_TO_BAND[_a] = "five_to_eleven"
for _a in range(12, 18):
    _AGE_TO_BAND[_a] = "twelve_to_seventeen"
for _a in range(18, 60):
    _AGE_TO_BAND[_a] = "eighteen_to_fiftynine"
for _a in range(60, 101):
    _AGE_TO_BAND[_a] = "sixty_plus"

_AGE_BAND_FIELDS = ("zero_to_four", "five_to_eleven", "twelve_to_seventeen", "eighteen_to_fiftynine", "sixty_plus")

# (suffix in accum dict, Sex enum value)
_SEX_MAP = [
    ("male", SaddPopulation.Sex.MALE),
    ("female", SaddPopulation.Sex.FEMALE),
    ("total", SaddPopulation.Sex.BOTH),
]


def _parse_wpp_file(file):
    """Stream the WPP CSV row-by-row and aggregate into one entry per (iso3, year).

    Returns (errors, aggregated_rows).
    - errors: list of {field, messages} dicts; non-empty means nothing should be written.
    - aggregated_rows: list of dicts with keys iso3, year, and
      '{band}_{suffix}' for band in _AGE_BAND_FIELDS and suffix in male/female/total.
      Population sums are in WPP thousands (float); _apply_wpp_rows converts to counts.
    """
    errors = []
    file.seek(0)
    reader = csv.DictReader(codecs.iterdecode(file, "utf-8"))

    missing = _REQUIRED_WPP_COLUMNS - set(reader.fieldnames or [])
    if missing:
        return [{"field": "file", "messages": f"Missing required columns: {', '.join(sorted(missing))}."}], None

    # (iso3, year) → {'{band}_{suffix}': float}
    accum = defaultdict(lambda: {f"{b}_{s}": 0.0 for b in _AGE_BAND_FIELDS for s in ("male", "female", "total")})

    for row_num, row in enumerate(reader, start=2):  # row 1 is the header
        if row.get("LocTypeName") != _WPP_LOCATION_TYPE:
            continue

        iso3 = (row.get("ISO3_code") or "").strip()

        time_raw = row.get("Time", "")
        try:
            year = int(time_raw) - 1  # WPP 1-Jan year → end-of-previous-year stock
        except (ValueError, TypeError):
            errors.append({"field": f"row_{row_num}", "messages": f"Time: '{time_raw}' is not a valid integer."})
            continue

        age_grp = (row.get("AgeGrp") or "").strip()
        if age_grp == "100+":
            age_int = 100
        else:
            try:
                age_int = int(age_grp)
            except (ValueError, TypeError):
                errors.append({"field": f"row_{row_num}", "messages": f"AgeGrp: '{age_grp}' is not a valid age group."})
                continue

        band = _AGE_TO_BAND.get(age_int)
        if band is None:
            errors.append(
                {
                    "field": f"row_{row_num}",
                    "messages": f"AgeGrp: {age_grp} is out of range (expected 0–100+).",
                }
            )
            continue

        row_ok = True
        pop = {}
        for col, suffix in [("PopMale", "male"), ("PopFemale", "female"), ("PopTotal", "total")]:
            raw = row.get(col, "")
            try:
                pop[suffix] = float(raw)
            except (ValueError, TypeError):
                errors.append({"field": f"row_{row_num}", "messages": f"{col}: '{raw}' is not a valid number."})
                row_ok = False

        if not row_ok:
            continue

        key = (iso3, year)
        for suffix, val in pop.items():
            accum[key][f"{band}_{suffix}"] += val

    if errors:
        return errors, None

    rows = [{"iso3": iso3, "year": year, **sums} for (iso3, year), sums in accum.items()]
    return [], rows


@transaction.atomic
def _apply_wpp_rows(aggregated_rows, user):
    """Archive active rows that changed, insert new active rows; skip unchanged ones.

    All comparison and writes happen in bulk: one SELECT, one UPDATE, one INSERT.
    """
    iso3_to_country = CaseInsensitiveDict({c.iso3: c for c in Country.objects.filter(iso3__isnull=False)})

    active_index = {(row.country_id, row.year, row.sex): row for row in SaddPopulation.objects.filter(is_active=True)}

    now = timezone.now()
    to_deactivate_ids = []
    to_create = []

    for agg in aggregated_rows:
        country = iso3_to_country.get(agg["iso3"])
        if country is None:
            continue  # ISO3 not in Helix (e.g. aggregated WPP regions)

        year = agg["year"]

        for suffix, sex_enum in _SEX_MAP:
            # WPP values are in thousands; convert to actual integer population count.
            values = {band: round(agg[f"{band}_{suffix}"] * 1000) for band in _AGE_BAND_FIELDS}

            key = (country.id, year, sex_enum)
            existing = active_index.get(key)

            if existing is not None:
                if all(getattr(existing, band) == values[band] for band in _AGE_BAND_FIELDS):
                    continue  # unchanged — leave the row alone
                to_deactivate_ids.append(existing.id)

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

    if to_deactivate_ids:
        SaddPopulation.objects.filter(id__in=to_deactivate_ids).update(
            is_active=False,
            last_modified_by=user,
            modified_at=now,
        )

    if to_create:
        SaddPopulation.objects.bulk_create(to_create)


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


class SaddUploadPopulation(graphene.Mutation):
    class Arguments:
        file = Upload(required=True)

    errors = graphene.List(graphene.NonNull(CustomErrorType))
    ok = graphene.Boolean()

    @staticmethod
    @is_authenticated()
    @permission_checker(["country.upload_sadd_population"])
    def mutate(root, info, file):
        max_size = getattr(settings, "SADD_WPP_MAX_FILE_SIZE", 536870912)  # 512 MB default
        if file.size > max_size:
            return SaddUploadPopulation(
                errors=[
                    {
                        "field": "file",
                        "messages": (
                            f"File is too large ({filesizeformat(file.size)}). "
                            f"Maximum allowed is {filesizeformat(max_size)}."
                        ),
                    }
                ],
                ok=False,
            )

        errors, aggregated_rows = _parse_wpp_file(file)
        if errors:
            return SaddUploadPopulation(errors=errors, ok=False)

        _apply_wpp_rows(aggregated_rows, user=info.context.user)
        return SaddUploadPopulation(errors=None, ok=True)


class Mutation:
    create_summary = CreateSummary.Field()
    create_contextual_analysis = CreateContextualAnalysis.Field()
    export_countries = ExportCountries.Field()
    export_monitoring_sub_regions = ExportMonitoringSubRegions.Field()
    export_household_size = ExportHouseholdSize.Field()
    sadd_upload_population = SaddUploadPopulation.Field()
