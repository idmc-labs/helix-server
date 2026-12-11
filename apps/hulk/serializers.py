import contextlib
from uuid import uuid4

from django.conf import settings
from django.db import connection, transaction
from django.utils.translation import gettext
from rest_framework import serializers

from .bulk.edit import BULK_EDIT_ACTIONS
from .models import HulkBulkImport, HulkBulkImportDataset
from .tasks import process_hulk_bulk_import

# Statuses that count as an "active" import for the single-import global lock.
_ACTIVE_IMPORT_STATUSES = (
    HulkBulkImport.HULK_BULK_IMPORT_STATUS.PENDING,
    HulkBulkImport.HULK_BULK_IMPORT_STATUS.IN_PROGRESS,
)

# Fixed key for the transaction-scoped Postgres advisory lock that serializes
# the "is another import active?" check-then-create. Any stable arbitrary
# bigint works; 0x48554C4B is ASCII "HULK".
_ACTIVE_IMPORT_ADVISORY_LOCK_KEY = 0x48554C4B

_ACTIVE_IMPORT_ERROR = gettext(
    "Another hulk bulk import is already pending or in progress. Wait for it to finish before starting a new one."
)


def _active_import_exists() -> bool:
    # Stale PENDING runs (task never delivered) are skipped first so they do
    # not hold the lock. IN_PROGRESS runs are freed by
    # ``fail_stale_hulk_bulk_imports``.
    HulkBulkImport.skip_stale_pending()
    return HulkBulkImport.objects.filter(status__in=_ACTIVE_IMPORT_STATUSES).exists()


@contextlib.contextmanager
def _single_active_import():
    """
    Transaction for creating a run while no other run is active.

    The ``validate()`` ``.exists()`` checks are a classic TOCTOU race: several
    concurrent requests can all observe "no active import" before any of them
    creates a row. A transaction-scoped advisory lock forces concurrent
    triggers through here one at a time; it is released when the transaction
    commits or rolls back. The re-check under the lock is authoritative.
    """
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(%s)", [_ACTIVE_IMPORT_ADVISORY_LOCK_KEY])
        if _active_import_exists():
            raise serializers.ValidationError(_ACTIVE_IMPORT_ERROR)
        yield


def _enqueue(bulk: HulkBulkImport, task_id: str, context: dict):
    if context.get("RUN_TASK_SYNC", False):
        process_hulk_bulk_import(bulk.pk)
    else:
        transaction.on_commit(lambda: process_hulk_bulk_import.apply_async(args=[bulk.pk], task_id=task_id))


# Dataset types that only bulk edits create.
_BULK_EDIT_ONLY_IMPORT_TYPES = (HulkBulkImportDataset.HULK_BULK_IMPORT_DATASET_IMPORT_TYPE.FIGURE_LOCATION,)


class HulkBulkImportDatasetCreateSerializer(serializers.Serializer):
    """One entry in the ``datasets`` list of the create-mutation input."""

    # Graphene's ``Enum.from_enum(IntegerEnum)`` delivers the *integer value*
    # to resolvers, not the enum name string. Accept the integer choices so
    # validation passes; ``create()`` translates the value back to the enum
    # member when materialising the dataset row.
    import_type = serializers.ChoiceField(
        choices=[
            (t.value, t.name)
            for t in HulkBulkImportDataset.HULK_BULK_IMPORT_DATASET_IMPORT_TYPE
            if t not in _BULK_EDIT_ONLY_IMPORT_TYPES
        ],
    )
    import_file = serializers.FileField()


class HulkBulkImportSerializer(serializers.Serializer):
    """
    Trigger a HulkBulkImport with one ``HulkBulkImportDataset`` row per
    resource type. Duplicate ``import_type`` values are rejected.
    """

    name = serializers.CharField(required=False, allow_blank=True, allow_null=True, max_length=255)
    datasets = HulkBulkImportDatasetCreateSerializer(many=True)

    def validate_datasets(self, value):
        if not value:
            raise serializers.ValidationError(gettext("At least one dataset is required."))
        seen = set()
        for ds in value:
            t = ds["import_type"]
            if t in seen:
                raise serializers.ValidationError(
                    gettext("Duplicate dataset for import_type %(t)s.") % {"t": t},
                )
            seen.add(t)
        return value

    def validate(self, attrs):
        # Global lock: only one bulk import may be active at a time. Reject
        # creation if any row is still PENDING or IN_PROGRESS, after skipping
        # PENDING rows older than WAIT_TIME_THRESHOLD_IN_MINUTES.
        #
        # This is an early, best-effort check to fail fast (and avoid writing
        # the uploaded files to storage) when an import is obviously already
        # running. It is NOT concurrency-safe on its own — the authoritative
        # guard is the advisory-lock-protected re-check in ``create()``.
        if _active_import_exists():
            raise serializers.ValidationError(_ACTIVE_IMPORT_ERROR)
        return attrs

    def update(self, instance, validated_data):
        raise serializers.ValidationError(gettext("Update not allowed"))

    def create(self, validated_data):
        # NOTE: ``HulkBulkImportDataset.upload_*_file`` callables embed
        # ``instance.bulk_import_id`` and ``instance.import_type.name`` in the
        # storage key. We have to create the parent + child rows *before*
        # saving each file so those values are populated when ``upload_to``
        # fires; otherwise the keys end up containing ``hulk/bulk-operation/
        # None/datasets/None/...``.
        request = self.context["request"]
        datasets = validated_data["datasets"]

        # Pre-generate the Celery task id so it is persisted on the row before
        # the worker can pick the job up — lets admins look up AsyncResult by
        # the id stored on the bulk import.
        task_id = str(uuid4())

        with _single_active_import():
            bulk = HulkBulkImport.objects.create(
                name=validated_data.get("name"),
                created_by=request.user,
                celery_task_id=task_id,
            )
            for entry in datasets:
                import_type_value = entry["import_type"]  # int value
                upload = entry["import_file"]
                ds = HulkBulkImportDataset.objects.create(
                    bulk_import=bulk,
                    import_type=int(import_type_value),
                )
                ds.import_file.save(upload.name, upload, save=True)

        _enqueue(bulk, task_id, self.context)
        return bulk


class HulkBulkEditSerializer(serializers.Serializer):
    """
    Trigger a HULK bulk edit: one run with one dataset holding the edit file.

    The file is stored as is; the worker parses it (apps.hulk.bulk.edit).
    """

    name = serializers.CharField(max_length=255)
    trigger_action = serializers.ChoiceField(choices=HulkBulkImport.HULK_BULK_EDIT_TRIGGER_ACTION.choices)
    edit_file = serializers.FileField()

    def validate_edit_file(self, value):
        max_bytes = settings.HULK_BULK_EDIT_MAX_BYTES
        if value.size > max_bytes:
            raise serializers.ValidationError(
                gettext("Edit file is %(size)s bytes, over the limit of %(limit)s bytes (HULK_BULK_EDIT_MAX_BYTES).")
                % {"size": value.size, "limit": max_bytes}
            )
        return value

    def validate(self, attrs):
        # Early check; ``create()`` re-checks under the advisory lock.
        if _active_import_exists():
            raise serializers.ValidationError(_ACTIVE_IMPORT_ERROR)
        return attrs

    def update(self, instance, validated_data):
        raise serializers.ValidationError(gettext("Update not allowed"))

    def create(self, validated_data):
        action = BULK_EDIT_ACTIONS[validated_data["trigger_action"]]
        upload = validated_data["edit_file"]
        task_id = str(uuid4())
        with _single_active_import():
            bulk = HulkBulkImport.objects.create(
                name=validated_data["name"],
                trigger_action=action.trigger_action,
                created_by=self.context["request"].user,
                celery_task_id=task_id,
            )
            # The dataset row exists before the file is saved, so ``upload_to`` sees its ids.
            dataset = HulkBulkImportDataset.objects.create(bulk_import=bulk, import_type=action.import_type)
            dataset.import_file.save(upload.name, upload, save=True)

        _enqueue(bulk, task_id, self.context)
        return bulk
