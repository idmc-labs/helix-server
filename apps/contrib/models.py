import collections
import logging
import re
import typing
import unicodedata
import uuid
from collections import OrderedDict
from uuid import uuid4

from django.apps import apps
from django.contrib.postgres.fields import ArrayField
from django.db import models, transaction
from django.db.models import JSONField
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django_enumfield import enum

from apps.common.utils import EXTERNAL_ARRAY_SEPARATOR
from apps.contrib.redis_client_track import set_client_ids_in_redis
from apps.users.models import User
from utils.fields import CachedFileField

logger = logging.getLogger(__name__)


def global_upload_to(instance, filename: str) -> str:
    return f"contrib/{instance.__class__.__name__.lower()}/{uuid4()}/{uuid4()}/{filename}"


# TODO: Either remove this or use this where uuid are used
class UUIDAbstractModel(models.Model):
    uuid = models.UUIDField(verbose_name="UUID", unique=True, blank=True, default=uuid4)

    class Meta:
        abstract = True


class ArchiveAbstractModel(models.Model):
    old_id = models.CharField(verbose_name=_("Old primary key"), max_length=32, null=True, blank=True)

    class Meta:
        abstract = True


class MetaInformationAbstractModel(models.Model):
    created_at = models.DateTimeField(verbose_name=_("Created At"), auto_now_add=True)
    modified_at = models.DateTimeField(verbose_name=_("Modified At"), auto_now=True)
    created_by = models.ForeignKey(
        "users.User",
        verbose_name=_("Created By"),
        blank=True,
        null=True,
        related_name="created_%(class)s",
        on_delete=models.SET_NULL,
    )
    last_modified_by = models.ForeignKey(
        "users.User", verbose_name=_("Last Modified By"), blank=True, null=True, related_name="+", on_delete=models.SET_NULL
    )
    version_id = models.CharField(verbose_name=_("Version"), max_length=16, blank=True, null=True)

    created_by_id: typing.Optional[int]
    last_modified_by_id: typing.Optional[int]

    class Meta:
        abstract = True


class MetaInformationArchiveAbstractModel(ArchiveAbstractModel, MetaInformationAbstractModel):
    class Meta:
        abstract = True


class Attachment(MetaInformationAbstractModel):
    ALLOWED_MIMETYPES = (
        # text
        "application/x-abiword",
        "text/csv",
        "application/msword",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/epub+zip",
        "application/vnd.oasis.opendocument.presentation",
        "application/vnd.oasis.opendocument.spreadsheet",
        "application/vnd.oasis.opendocument.text",
        "application/pdf",
        "application/xml",
        "text/xml",
        "application/vnd.ms-powerpoint",
        "application/xhtml+xml",
        "application/vnd.ms-excel",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        "application/rtf",
        "text/javascript",
        "text/html",
        "text/calendar",
        "text/plain",
        # image
        "image/gif",
        "image/jpg",
        "image/jpeg",
        "image/png",
        "image/svg+xml",
        "image/tiff",
        "image/webp",
        "image/bmp",
        "image/vnd.microsoft.icon",
    )

    class FOR_CHOICES(enum.Enum):
        ENTRY = 0
        COMMUNICATION = 1
        CONTEXTUAL_UPDATE = 2

    attachment = CachedFileField(
        verbose_name=_("Attachment"),
        blank=False,
        null=False,
        upload_to=global_upload_to,
        max_length=2000,
    )
    attachment_for = enum.EnumField(
        enum=FOR_CHOICES,
        verbose_name=_("Attachment for"),
        null=True,
        blank=True,
        help_text=_("The type of instance for which attachment was uploaded for"),
    )
    file_size = models.BigIntegerField(verbose_name=_("File Size"), blank=True, null=True)
    is_file_uploaded = models.BooleanField(verbose_name=_("Is file uploaded?"), default=False)
    mimetype = models.CharField(verbose_name=_("Mimetype"), max_length=256, blank=True, null=True)
    encoding = models.CharField(verbose_name=_("Encoding"), max_length=256, blank=True, null=True)
    filetype_detail = models.CharField(verbose_name=_("File type detail"), max_length=2000, blank=True, null=True)


class SoftDeleteQueryset(models.QuerySet):
    def delete(self):
        # Archiving, not removal — mirrors SoftDeleteModel.delete() so a queryset-level
        # delete (the Django admin's "Delete selected", among others) cannot destroy rows
        # that live records still reference.
        self.update(deleted_on=timezone.now())

    # Django marks its own QuerySet.delete this way and Manager.from_queryset honours it, so
    # `Model.objects.delete()` does not exist. An override without the marker is copied onto
    # the manager, where it archives every row in the table.
    delete.alters_data = True
    delete.queryset_only = True


class SoftDeleteModel(models.Model):
    # `deleted_on` marks an archived row, not a removed one: the record stays readable and
    # keeps its associations, and only the lists that offer it for selection hide it.
    deleted_on = models.DateTimeField(null=True, blank=True)

    # A non-filtering manager: it keeps the soft-delete `delete()` but hides nothing. A
    # filtering default manager also removes the row from every relation traversal, so
    # archiving an organization stripped it from the publishers/sources of entries and figures
    # that were never archived — the live record lost part of its provenance. Hiding is a LIST
    # concern, so the lists that offer organizations for selection exclude archived rows
    # themselves and every other read keeps showing the real association.
    objects = SoftDeleteQueryset.as_manager()

    def delete(self, *args, **kwargs):
        self.deleted_on = timezone.now()
        self.save()
        return self

    def undelete(self, *args, **kwargs):
        self.deleted_on = None
        self.save()
        return self

    class Meta:
        abstract = True


class SourcePreview(MetaInformationAbstractModel):
    class PREVIEW_STATUS(enum.Enum):
        PENDING = 0
        COMPLETED = 1
        FAILED = 2
        IN_PROGRESS = 3
        KILLED = 4

        __labels__ = {
            PENDING: _("Pending"),
            COMPLETED: _("Completed"),
            FAILED: _("Failed"),
            IN_PROGRESS: _("In Progress"),
            KILLED: _("Killed"),
        }

    url = models.URLField(verbose_name=_("Source URL"), max_length=2000)
    token = models.CharField(verbose_name=_("Token"), max_length=64, db_index=True, blank=True, null=True)
    pdf = CachedFileField(
        verbose_name=_("Rendered Pdf"),
        blank=True,
        null=True,
        upload_to=global_upload_to,
        max_length=2000,
    )
    status = enum.EnumField(enum=PREVIEW_STATUS, default=PREVIEW_STATUS.PENDING)
    remark = models.TextField(verbose_name=_("Remark"), blank=True, null=True)

    @classmethod
    def get_pdf(cls, data: dict, instance: "SourcePreview" = None) -> "SourcePreview":
        """
        Based on the url, generate a pdf and store it.
        """
        from apps.entry.tasks import generate_pdf

        url = data["url"]
        created_by = data.get("created_by")
        last_modified_by = data.get("last_modified_by")
        if not instance:
            token = str(uuid.uuid4())
            instance = cls(token=token)
        instance.url = url
        instance.created_by = created_by
        instance.last_modified_by = last_modified_by
        instance.save()

        transaction.on_commit(lambda: generate_pdf.delay(instance.pk))
        return instance


def excel_upload_to(instance, filename: str) -> str:
    return f"contrib/excel/{uuid4()}/{instance.download_type}/{filename}"


def bulk_operation_snapshot(instance, filename: str) -> str:
    return f"contrib/bulk-operation/{uuid4()}/{instance.action.name}/{filename}"


class ExcelDownload(MetaInformationAbstractModel):
    # excelExports
    ORDERING_ALLOWLIST = frozenset(
        {
            "completed_at",
            "created_at",
            "download_type",
            "file_size",
            "id",
            "modified_at",
            "started_at",
            "status",
        }
    )

    class EXCEL_GENERATION_STATUS(enum.Enum):
        PENDING = 0
        IN_PROGRESS = 1
        COMPLETED = 2
        FAILED = 3
        KILLED = 4

    class DOWNLOAD_TYPES(enum.Enum):
        CRISIS = 0
        EVENT = 1
        COUNTRY = 2
        ENTRY = 3
        FIGURE = 4
        ORGANIZATION = 5
        CONTACT = 6
        REPORT = 7
        ACTOR = 8
        INDIVIDUAL_REPORT = 9
        TRACKING_DATA = 10
        PARKING_LOT = 11
        FIGURE_TAG = 12
        USER = 13
        CONTEXT_OF_VIOLENCE = 14
        MONITORING_SUB_REGION = 15
        CLIENT = 16
        AHHS = 17

    started_at = models.DateTimeField(
        verbose_name=_("Started at"),
        blank=True,
        null=True,
    )
    completed_at = models.DateTimeField(
        verbose_name=_("Completed at"),
        blank=True,
        null=True,
    )
    download_type = enum.EnumField(
        DOWNLOAD_TYPES,
        null=False,
        blank=False,
    )
    status = enum.EnumField(
        EXCEL_GENERATION_STATUS,
        default=EXCEL_GENERATION_STATUS.PENDING,
    )
    file = CachedFileField(
        verbose_name=_("Excel File"),
        blank=True,
        null=True,
        upload_to=excel_upload_to,
        max_length=2000,
    )
    file_size = models.IntegerField(
        verbose_name=_("File Size"),
        blank=True,
        null=True,
    )
    filters = JSONField(
        verbose_name=_("Filters"),
        blank=True,
        null=True,
    )

    def get_model_sheet_data_getter(self):
        mapper = {
            self.DOWNLOAD_TYPES.CRISIS: apps.get_model("crisis", "Crisis"),
            self.DOWNLOAD_TYPES.EVENT: apps.get_model("event", "Event"),
            self.DOWNLOAD_TYPES.COUNTRY: apps.get_model("country", "Country"),
            self.DOWNLOAD_TYPES.ENTRY: apps.get_model("entry", "Entry"),
            self.DOWNLOAD_TYPES.FIGURE: apps.get_model("entry", "Figure"),
            self.DOWNLOAD_TYPES.ORGANIZATION: apps.get_model("organization", "Organization"),
            self.DOWNLOAD_TYPES.CONTACT: apps.get_model("contact", "Contact"),
            self.DOWNLOAD_TYPES.REPORT: apps.get_model("report", "Report"),
            self.DOWNLOAD_TYPES.ACTOR: apps.get_model("event", "Actor"),
            self.DOWNLOAD_TYPES.INDIVIDUAL_REPORT: apps.get_model("report", "Report"),
            self.DOWNLOAD_TYPES.TRACKING_DATA: apps.get_model("contrib", "ClientTrackInfo"),
            self.DOWNLOAD_TYPES.PARKING_LOT: apps.get_model("parking_lot", "ParkedItem"),
            self.DOWNLOAD_TYPES.FIGURE_TAG: apps.get_model("entry", "FigureTag"),
            self.DOWNLOAD_TYPES.USER: apps.get_model("users", "User"),
            self.DOWNLOAD_TYPES.CONTEXT_OF_VIOLENCE: apps.get_model("event", "ContextOfViolence"),
            self.DOWNLOAD_TYPES.MONITORING_SUB_REGION: apps.get_model("country", "MonitoringSubRegion"),
            self.DOWNLOAD_TYPES.CLIENT: apps.get_model("contrib", "Client"),
            self.DOWNLOAD_TYPES.AHHS: apps.get_model("country", "HouseholdSize"),
        }
        model = mapper.get(self.download_type)
        if not model:
            raise AttributeError(f"Excel mapper cannot find model={model.name} in mapping.")
        if not hasattr(model, "get_excel_sheets_data"):
            raise AttributeError(f"Excel sheet data getter missing for {model.name}")
        return model.get_excel_sheets_data

    def trigger_excel_generation(self, request, model_instance_id=None):
        """
        This should trigger the excel file generation based on the
        given request. Filters are preserved within the instance.

        Is called by serializer.create method
        """
        from apps.contrib.tasks import generate_excel_file

        transaction.on_commit(
            lambda: generate_excel_file.delay(self.pk, request.user.id, model_instance_id=model_instance_id)
        )


class Client(MetaInformationAbstractModel):
    # clientList
    ORDERING_ALLOWLIST = frozenset(
        {
            "acronym",
            "code",
            "contact_email",
            "contact_name",
            "contact_website",
            "created_at",
            "created_by",
            "created_by__full_name",
            "description",
            "id",
            "is_active",
            "last_modified_by",
            "last_modified_by__full_name",
            "modified_at",
            "name",
            "opted_out_of_emails",
            "other_notes",
            "share_source",
            "type",
        }
    )

    class CLIENT_TYPE(enum.Enum):
        ACADEMIA_THINK_TANK = 0
        ONG_INGO = 1
        INTERGOVERNMENTAL_ORGANIZATION = 2
        GOVERNMENT = 3
        ICRC_IFRC_RED_CROSS = 4
        UN = 5
        OTHER = 6

        __labels__ = {
            ACADEMIA_THINK_TANK: _("Academia/Think Tank"),
            ONG_INGO: _("ONG/INGO"),
            INTERGOVERNMENTAL_ORGANIZATION: _("Intergovernmental Organization"),
            GOVERNMENT: _("Government"),
            ICRC_IFRC_RED_CROSS: _("ICRC/IFRC/Red Cross"),
            UN: _("UN"),
            OTHER: _("Other"),
        }

    class USE_CASE_TYPES(enum.Enum):
        ANTICIPATORY_ACTION = 0
        RESPONSE = 1
        PREVENTION = 2
        RESEARCH_DATA_ANALYSIS = 3
        MODELLING_FORECASTING = 4
        DATA_SHARING_EXTERNAL_REPOSITORIES = 5
        OTHER = 6

        __labels__ = {
            ANTICIPATORY_ACTION: _("Anticipatory action"),
            RESPONSE: _("Response"),
            PREVENTION: _("Prevention"),
            RESEARCH_DATA_ANALYSIS: _("Research / Data analysis"),
            MODELLING_FORECASTING: _("Modelling/Data science project/forecasting"),
            DATA_SHARING_EXTERNAL_REPOSITORIES: _("Data Sharing and External Repositories Usage"),
            OTHER: _("Other"),
        }

    name = models.CharField(max_length=255)
    code = models.CharField(max_length=100, unique=True, verbose_name=_("Client Code"), editable=False)
    acronym = models.CharField(max_length=255, verbose_name=_("Client Acronym"), blank=True, null=True)
    contact_name = models.CharField(
        max_length=255,
        verbose_name=_("Client Contact Name"),
        help_text=_("Client Contact Name: focal person"),
        blank=False,
        null=True,
    )
    contact_email = models.EmailField(
        verbose_name=_("Client Contact Email"),
        help_text=_("Client Contact Email: email focal person"),
        blank=False,
        null=True,
    )
    contact_website = models.URLField(
        max_length=2000,
        verbose_name=_("Client Contact Website"),
        help_text=_("Client Contact Website: link to the website (IDMC application)"),
        blank=True,
        null=True,
    )
    opted_out_of_emails = models.BooleanField(verbose_name="Opted out of receiving emails", default=False)
    use_cases = ArrayField(base_field=enum.EnumField(USE_CASE_TYPES, verbose_name=_("Use case")), null=False, default=list)
    other_notes = models.TextField(verbose_name=_("Notes"), null=True, blank=True)
    description = models.TextField(verbose_name=_("Description"), null=True, blank=True)
    is_active = models.BooleanField(verbose_name=_("Is active?"), default=False)
    share_source = models.BooleanField(verbose_name=_("Share source?"), default=False)
    type = enum.EnumField(enum=CLIENT_TYPE, default=CLIENT_TYPE.OTHER)

    def __str__(self):
        return self.code

    @classmethod
    def get_excel_sheets_data(cls, user_id, filters):
        """
        Generates data for Excel sheets based on filters applied to the client queryset.

        Parameters:
            user_id: The ID of the user requesting the data.
            filters: A dictionary of filters to apply to the client queryset.

        Returns:
            A dictionary containing headers, data, formulae, and a transformer function for Excel sheet generation.
        """
        from apps.contrib.filters import ClientFilter

        class DummyRequest:
            def __init__(self, user):
                self.user = user

        headers = OrderedDict(
            id="ID",
            name="Name",
            code="Code",
            acronym="Acronym",
            contact_name="Contact Name",
            contact_email="Contact Email",
            contact_website="Website",
            use_cases="Use cases",
            other_notes="Notes",
            description="Description",
            opted_out_of_emails="Opted out of receiving emails",
            created_by__full_name="Created By",
            created_at="Created At",
            last_modified_by__full_name="Last Modified By",
            modified_at="Modified At",
            is_active="Active",
            type="Type",
        )

        data = ClientFilter(
            data=filters,
            request=DummyRequest(user=User.objects.get(id=user_id)),
        ).qs.order_by("created_at")

        def transformer(datum):
            transformed_use_cases = [
                getattr(Client.USE_CASE_TYPES.get(use_case), "label", "") for use_case in datum["use_cases"]
            ]
            return {
                **datum,
                "use_cases": EXTERNAL_ARRAY_SEPARATOR.join(transformed_use_cases),
                "is_active": "Yes" if datum["is_active"] else "No",
                "opted_out_of_emails": "Yes" if datum["opted_out_of_emails"] else "No",
                "type": Client.CLIENT_TYPE.get(datum["type"]).label,
            }

        return {
            "headers": headers,
            "data": data.values(*[header for header in headers.keys()]),
            "formulae": None,
            "transformer": transformer,
        }

    def save(self, *args, **kwargs):
        instance = super().save(*args, **kwargs)
        client_ids = list(Client.objects.values_list("code", flat=True))
        set_client_ids_in_redis(client_ids)
        return instance

    def delete(self, *args, **kwargs):
        deleted = super().delete(*args, **kwargs)
        client_ids = list(Client.objects.values_list("code", flat=True))
        set_client_ids_in_redis(client_ids)
        return deleted


class ClientTrackInfo(models.Model):
    # clientTrackInformationList
    ORDERING_ALLOWLIST = frozenset(
        {
            "api_name",
            "api_type",
            "client__code",
            "client__name",
            "id",
            "requests_per_day",
            "tracked_date",
        }
    )

    from apps.entry.models import ExternalApiDump

    client = models.ForeignKey("Client", on_delete=models.CASCADE)
    api_type = models.CharField(
        max_length=40,
        choices=ExternalApiDump.ExternalApiType.choices,
    )
    requests_per_day = models.IntegerField()
    tracked_date = models.DateField()

    class Meta:
        unique_together = ("client", "api_type", "tracked_date")

    def __str__(self):
        return f"{self.client} - {self.tracked_date}"

    @classmethod
    def get_excel_sheets_data(cls, user_id, filters):
        from apps.entry.models import ExternalApiDump

        from .filters import ClientTrackInfoFilter

        class DummyRequest:
            def __init__(self, user):
                self.user = user

            def build_absolute_uri(self, url):
                # FIXME: implement this with concatenation
                return url

        headers = OrderedDict(
            client_name="Client name",
            client_code="Client code",
            api_name="API",
            api_type="API type",
            tracked_date="Date",
            requests_per_day="Requests",
        )

        dummy_request = DummyRequest(user=User.objects.get(id=user_id))

        data = (
            ClientTrackInfoFilter(
                data=filters,
                request=dummy_request,
            )
            .qs.exclude(
                api_type="None",
            )
            .annotate(
                client_name=models.F("client__name"),
                client_code=models.F("client__code"),
                api_name=models.F("api_type"),
            )
            .order_by("-tracked_date")
        )

        def transformer(datum):
            metadata = ExternalApiDump.API_TYPE_METADATA[datum["api_type"]]
            return {
                **datum,
                "api_name": getattr(ExternalApiDump.ExternalApiType(datum["api_type"]), "label", ""),
                "api_example_request": metadata.get_example_request(dummy_request, datum["client_code"]),
                "api_response_type": metadata.response_type,
                "api_usage": metadata.get_usage(dummy_request, datum["client_code"]),
                "api_description": metadata.description,
            }

        return {
            "headers": OrderedDict(
                **headers,
                api_example_request="API Example Request",
                api_response_type="API Response",
                api_usage="API Usage",
                api_description="API Description",
            ),
            "data": data.values(*[header for header in headers.keys()]),
            "formulae": None,
            "transformer": transformer,
        }

    @classmethod
    def annotate_api_name(cls):
        from apps.entry.models import ExternalApiDump

        return {
            "api_name": models.Case(
                *[
                    models.When(api_type=enum_obj.value, then=models.Value(enum_obj.label, output_field=models.CharField()))
                    for enum_obj in ExternalApiDump.ExternalApiType
                ]
            )
        }


class BulkApiOperation(models.Model):
    # bulkApiOperations
    ORDERING_ALLOWLIST = frozenset(
        {
            "action",
            "completed_at",
            "created_at",
            "failure_count",
            "id",
            "started_at",
            "status",
            "success_count",
        }
    )

    class BULK_OPERATION_ACTION(enum.Enum):
        FIGURE_ROLE = 0
        FIGURE_EVENT = 1

        __labels__ = {
            FIGURE_ROLE: _("Figure Role"),
            FIGURE_EVENT: _("Figure Event"),
        }

    class BULK_OPERATION_STATUS(enum.Enum):
        PENDING = 0
        IN_PROGRESS = 1
        COMPLETED = 2
        FAILED = 3
        KILLED = 4

    QUERYSET_COUNT_THRESHOLD = 100
    WAIT_TIME_THRESHOLD_IN_MINUTES = 5

    created_at = models.DateTimeField(verbose_name=_("Created At"), auto_now_add=True)
    created_by = models.ForeignKey(
        "users.User",
        verbose_name=_("Created By"),
        related_name="created_%(class)s",
        on_delete=models.PROTECT,
    )
    # Runtime information
    started_at = models.DateTimeField(verbose_name=_("Started At"), null=True, blank=True)
    completed_at = models.DateTimeField(verbose_name=_("Completed At"), null=True, blank=True)

    # User provided fields
    action = enum.EnumField(enum=BULK_OPERATION_ACTION)
    filters = JSONField(
        verbose_name=_("Filters"),
        blank=True,
        null=True,
    )
    payload = JSONField(
        verbose_name=_("Operation Payload"),
        blank=True,
        null=True,
    )

    # System generated fields
    status = enum.EnumField(enum=BULK_OPERATION_STATUS, default=BULK_OPERATION_STATUS.PENDING)
    # Output from operation
    success_count = models.PositiveIntegerField(blank=True, null=True)
    success_list = models.JSONField(default=list)
    failure_count = models.PositiveIntegerField(blank=True, null=True)
    failure_list = models.JSONField(default=list)
    snapshot = CachedFileField(
        verbose_name=_("Existing data snapshot"),
        blank=True,
        null=True,
        upload_to=bulk_operation_snapshot,
        max_length=2000,
    )

    get_action_display: typing.Callable
    get_status_display: typing.Callable

    def __str__(self):
        return f"{self.get_action_display()}-{self.pk}"

    def update_status(self, status: BULK_OPERATION_STATUS, commit=True):
        # If status has changed
        if status != self.status:
            if status == self.BULK_OPERATION_STATUS.IN_PROGRESS:
                self.started_at = timezone.now()
            elif status in [
                self.BULK_OPERATION_STATUS.COMPLETED,
                self.BULK_OPERATION_STATUS.FAILED,
                self.BULK_OPERATION_STATUS.KILLED,
            ]:
                self.completed_at = timezone.now()
        self.status = status
        if commit:
            self.save(update_fields=("status",))


def generate_key(name: str) -> str:
    """A stable key from a name: upper case, words joined by underscores."""
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^A-Za-z0-9]+", "_", ascii_name).strip("_").upper()


def backfill_keys(apps, app_label: str, model_names: typing.Iterable[str]):
    """Data migration: give every row of the given models a key generated from its name.

    Refuses to write if a name yields an empty key or rows in one model share a key. Lists all
    clashes across models in one error; rename rows before rerunning. Keys are never suffixed.
    """
    updates = []
    problems = []
    for model_name in model_names:
        model = apps.get_model(app_label, model_name)
        rows = list(model.objects.order_by("id"))
        by_key = collections.defaultdict(list)
        for row in rows:
            if not row.key:
                row.key = generate_key(row.name)
            by_key[row.key].append(row)
        for key, same_key_rows in by_key.items():
            names = ", ".join(f"id={row.id} {row.name!r}" for row in same_key_rows)
            if not key:
                problems.append(f"{model.__name__}: no key can be made from: {names}")
            elif len(same_key_rows) > 1:
                problems.append(f"{model.__name__}: key {key!r} is shared by: {names}")
        updates.append((model, rows))
    if problems:
        message = "Cannot backfill keys, resolve these first:\n" + "\n".join(f"  - {problem}" for problem in problems)
        # Printed so the list shows plainly in the `migrate` output, logged so it reaches the server logs.
        print(f"\n{message}\n")
        logger.error(message)
        raise ValueError(message)
    for model, rows in updates:
        model.objects.bulk_update(rows, ["key"])


class KeyedAbstractModel(models.Model):
    """Adds a stable `key`, generated once from `name` when the row is created.

    The key never follows a later rename, is unique within the model's table and is not editable
    through forms or the admin.
    """

    key = models.CharField(verbose_name=_("Key"), max_length=256, null=True, editable=False)
    name: str

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        if not self.key:
            self.key = generate_key(self.name)
        super().save(*args, **kwargs)
