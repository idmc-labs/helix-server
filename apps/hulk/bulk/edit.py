"""
HULK bulk edits: Hawk's write-back of job results (apps.hawk.jobs).

A bulk edit run has one dataset. Its import file is JSONL, one
``{"id", "fields", "preconditions"}`` object per line. Each entity is written in
its own transaction, only to the action's allowlisted fields, and only while its
``hawk_hash`` still matches the precondition. The precondition is compared with
the hash of the entity's current input, rebuilt under the row lock; when that
differs from the stored ``hawk_hash``, the entity gets the new hash and is flagged
again. The writes use ``save(update_fields=...)``: no full-model validation, no
``modified_at`` change, no notifications. The change record holds the values as
stored, after save-time transforms such as bleach.

Outcomes go to the dataset's files, one JSON object per line:

* ``success_file``: ``{"id", "status": "written", "previous", "updated"}``
* ``failure_file``: ``{"id"?, "line", "status", "reason"}`` with status
  ``rejected`` (structural error), ``stale``, ``not_found`` or ``invalid``
* ``skip_file``: ``{"id", "status"}`` with status ``unchanged`` or ``run_skipped``
"""

from __future__ import annotations

import itertools
import json
import logging
import typing
from collections import Counter
from dataclasses import dataclass

from celery.exceptions import SoftTimeLimitExceeded
from django.conf import settings
from django.core.files.base import ContentFile
from django.db import connection, models, transaction
from django.utils import timezone
from rest_framework import serializers

from apps.entry.models import FigureLocation
from apps.hawk.jobs import (
    FILL_EVENT_NARRATIVE,
    FILL_PCODE,
    HAWK_JOBS,
    HawkJob,
    compute_hawk_hash,
    hash_change_values,
)
from apps.hulk.models import HulkBulkImport, HulkBulkImportDataset

from .handler import dump_jsonl

logger = logging.getLogger(__name__)

STATUS_WRITTEN = "written"
STATUS_UNCHANGED = "unchanged"
STATUS_RUN_SKIPPED = "run_skipped"
STATUS_REJECTED = "rejected"
STATUS_STALE = "stale"
STATUS_NOT_FOUND = "not_found"
STATUS_INVALID = "invalid"

MAX_ENTITY_ID = 2147483647
LINE_KEYS = frozenset({"id", "fields", "preconditions"})
PRECONDITION_KEYS = frozenset({"hawk_hash"})

DATASET_IMPORT_TYPE = HulkBulkImportDataset.HULK_BULK_IMPORT_DATASET_IMPORT_TYPE
TRIGGER_ACTION = HulkBulkImport.HULK_BULK_EDIT_TRIGGER_ACTION


class EnumNameField(serializers.ChoiceField):
    """A django_enumfield member, given and shown by name (``"ADM2"``)."""

    def __init__(self, enum_cls, **kwargs):
        self.enum_cls = enum_cls
        super().__init__(choices=[member.name for member in enum_cls], **kwargs)

    def to_internal_value(self, data):
        return self.enum_cls[super().to_internal_value(data)]

    def to_representation(self, value):
        return self.enum_cls(value).name


class HawkWriteFieldsSerializer(serializers.Serializer):
    """Field-level validation of one line's ``fields``. Only the given fields are validated."""

    hawk_processing_needed = serializers.BooleanField(required=False)
    hawk_version = serializers.IntegerField(min_value=1, max_value=MAX_ENTITY_ID, required=False)


def _max_length(model, field_name: str) -> int:
    return model._meta.get_field(field_name).max_length


class FillPcodeFieldsSerializer(HawkWriteFieldsSerializer):
    pcode = serializers.CharField(
        max_length=_max_length(FigureLocation, "pcode"),
        allow_null=True,
        allow_blank=True,
        required=False,
    )
    pcode_source = serializers.CharField(
        max_length=_max_length(FigureLocation, "pcode_source"),
        allow_null=True,
        allow_blank=True,
        required=False,
    )
    pcode_accuracy = EnumNameField(FigureLocation.PCODE_ACCURACY, allow_null=True, required=False)


class FillEventNarrativeFieldsSerializer(HawkWriteFieldsSerializer):
    event_narrative_hawk = serializers.CharField(
        allow_null=True,
        allow_blank=True,
        trim_whitespace=False,
        required=False,
    )


@dataclass(frozen=True)
class BulkEditAction:
    trigger_action: str
    job: HawkJob
    permission: str
    import_type: DATASET_IMPORT_TYPE
    serializer_class: typing.Type[HawkWriteFieldsSerializer]

    @property
    def allowed_fields(self) -> typing.FrozenSet[str]:
        return frozenset(self.job.output_fields) | {"hawk_processing_needed", "hawk_version"}

    @property
    def model(self) -> typing.Type[models.Model]:
        return self.job.model


BULK_EDIT_ACTIONS: typing.Dict[str, BulkEditAction] = {
    action.trigger_action: action
    for action in [
        BulkEditAction(
            trigger_action=TRIGGER_ACTION.FILL_PCODE,
            job=HAWK_JOBS[FILL_PCODE],
            permission="hulk.bulk_edit_fill_pcode",
            import_type=DATASET_IMPORT_TYPE.FIGURE_LOCATION,
            serializer_class=FillPcodeFieldsSerializer,
        ),
        BulkEditAction(
            trigger_action=TRIGGER_ACTION.FILL_EVENT_NARRATIVE,
            job=HAWK_JOBS[FILL_EVENT_NARRATIVE],
            permission="hulk.bulk_edit_fill_event_narrative",
            import_type=DATASET_IMPORT_TYPE.EVENT,
            serializer_class=FillEventNarrativeFieldsSerializer,
        ),
    ]
}


class _Line(typing.NamedTuple):
    line: int
    entity_id: typing.Optional[int]
    # The line's object when it passed the structural checks.
    data: typing.Optional[dict]
    error: typing.Optional[str]


def _entity_id(value) -> typing.Optional[int]:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    if not 1 <= value <= MAX_ENTITY_ID:
        return None
    return value


def _load_object(raw: bytes) -> typing.Tuple[typing.Optional[dict], typing.Optional[str]]:
    try:
        data = json.loads(raw.decode("utf-8"))
    except UnicodeDecodeError as e:
        return None, f"invalid utf-8: {e}"
    except (ValueError, RecursionError) as e:
        return None, f"invalid JSON: {e}"
    if not isinstance(data, dict):
        return None, "line is not a JSON object"
    return data, None


def _keys_error(label: str, keys: typing.Set[str], expected: typing.FrozenSet[str]) -> str:
    parts = [f"{label} keys must be exactly: {', '.join(sorted(expected))}"]
    missing = sorted(expected - keys)
    unknown = sorted(keys - expected)
    if missing:
        parts.append(f"missing: {', '.join(missing)}")
    if unknown:
        parts.append(f"unknown: {', '.join(unknown)}")
    return "; ".join(parts)


def _parse_line(line_no: int, raw: bytes, action: BulkEditAction) -> _Line:
    data, error = _load_object(raw)
    if data is None:
        return _Line(line_no, None, None, error)
    entity_id = _entity_id(data.get("id"))
    if set(data) != LINE_KEYS:
        return _Line(line_no, entity_id, None, _keys_error("line", set(data), LINE_KEYS))
    if entity_id is None:
        return _Line(line_no, None, None, f"id must be an integer from 1 to {MAX_ENTITY_ID}")
    fields = data["fields"]
    if not isinstance(fields, dict) or not fields:
        return _Line(line_no, entity_id, None, "fields must be a non-empty object")
    off_allowlist = sorted(set(fields) - action.allowed_fields)
    if off_allowlist:
        return _Line(
            line_no,
            entity_id,
            None,
            f"fields not allowed for {action.trigger_action}: {', '.join(off_allowlist)}",
        )
    preconditions = data["preconditions"]
    if not isinstance(preconditions, dict):
        return _Line(line_no, entity_id, None, "preconditions must be an object")
    if set(preconditions) != PRECONDITION_KEYS:
        return _Line(line_no, entity_id, None, _keys_error("preconditions", set(preconditions), PRECONDITION_KEYS))
    if not isinstance(preconditions["hawk_hash"], str):
        return _Line(line_no, entity_id, None, "preconditions.hawk_hash must be a string")
    return _Line(line_no, entity_id, data, None)


def _iter_lines(f: typing.Iterable[bytes]) -> typing.Iterator[typing.Tuple[int, bytes]]:
    """(line number, stripped line) for each non-blank line of an open edit file, read one line at a time."""
    for line_no, line in enumerate(f, start=1):
        line = line.strip()
        if line:
            yield line_no, line


def _read_lines(dataset: HulkBulkImportDataset, limit: int) -> typing.List[typing.Tuple[int, bytes]]:
    """The first ``limit`` non-blank lines of the edit file; reading stops there."""
    with dataset.import_file.open("rb") as f:
        return list(itertools.islice(_iter_lines(f), limit))


def _serializer_errors(errors: dict) -> str:
    return "; ".join(f"{field}: {' '.join(str(message) for message in messages)}" for field, messages in errors.items())


class _Outcomes:
    def __init__(self):
        self.success: typing.List[dict] = []
        self.failure: typing.List[dict] = []
        self.skip: typing.List[dict] = []

    def fail(self, status: str, line: int, reason: str, entity_id: typing.Optional[int] = None):
        row = {"line": line, "status": status, "reason": reason}
        if entity_id is not None:
            row = {"id": entity_id, **row}
        self.failure.append(row)


def _save_outcomes(dataset: HulkBulkImportDataset, outcomes: _Outcomes):
    dataset.success_count = len(outcomes.success)
    dataset.failure_count = len(outcomes.failure)
    dataset.skip_count = len(outcomes.skip)
    update_fields = ["success_count", "failure_count", "skip_count"]
    for field_name, filename, rows in [
        ("success_file", "success.jsonl", outcomes.success),
        ("failure_file", "failure.jsonl", outcomes.failure),
        ("skip_file", "skip.jsonl", outcomes.skip),
    ]:
        if rows:
            getattr(dataset, field_name).save(filename, ContentFile(dump_jsonl(rows)), save=False)
            update_fields.append(field_name)
    dataset.save(update_fields=update_fields)


class HulkBulkEditHandler:
    def __init__(self, bulk_import: HulkBulkImport):
        self.bulk_import = bulk_import
        self.action = BULK_EDIT_ACTIONS[bulk_import.trigger_action]
        self.outcomes = _Outcomes()

    def _start(self) -> bool:
        """Compare-and-set PENDING -> IN_PROGRESS, so a run never starts twice."""
        now = timezone.now()
        updated = HulkBulkImport.objects.filter(
            pk=self.bulk_import.pk,
            status=HulkBulkImport.HULK_BULK_IMPORT_STATUS.PENDING,
        ).update(
            status=HulkBulkImport.HULK_BULK_IMPORT_STATUS.IN_PROGRESS,
            started_at=now,
        )
        if updated == 0:
            self.bulk_import.refresh_from_db()
            logger.warning(
                "Skipping hulk bulk edit %s: status=%s (not PENDING)",
                self.bulk_import.pk,
                self.bulk_import.get_status_display(),
            )
            return False
        self.bulk_import.status = HulkBulkImport.HULK_BULK_IMPORT_STATUS.IN_PROGRESS
        self.bulk_import.started_at = now
        return True

    def handle(self) -> bool:
        if not self._start():
            return False
        succeeded = False
        dataset = None
        try:
            dataset = self.bulk_import.datasets.get()
            # One line over the limit is enough to refuse the run.
            succeeded = self.process(_read_lines(dataset, settings.HULK_BULK_EDIT_MAX_LINES + 1))
        except Exception:
            logger.exception("Failed to process hulk bulk edit: %s", self.bulk_import.pk)
        finally:
            if dataset is not None:
                try:
                    _save_outcomes(dataset, self.outcomes)
                except Exception:
                    logger.exception("Failed to persist results for hulk bulk edit: %s", self.bulk_import.pk)
                    succeeded = False
        if succeeded:
            self.bulk_import.update_status(HulkBulkImport.HULK_BULK_IMPORT_STATUS.COMPLETED)
            return True
        self.bulk_import.update_status(HulkBulkImport.HULK_BULK_IMPORT_STATUS.FAILED)
        return False

    def process(self, raw_lines: typing.List[typing.Tuple[int, bytes]]) -> bool:
        """Applies the edit lines. Returns False when the whole run is refused."""
        max_lines = settings.HULK_BULK_EDIT_MAX_LINES
        if len(raw_lines) > max_lines:
            reason = f"more than {max_lines} lines, over the limit (HULK_BULK_EDIT_MAX_LINES); nothing applied"
            logger.error("Refusing hulk bulk edit %s: %s", self.bulk_import.pk, reason)
            self.outcomes.failure.append({"status": STATUS_REJECTED, "reason": reason})
            return False

        lines = [_parse_line(line_no, raw, self.action) for line_no, raw in raw_lines]
        id_counts = Counter(line.entity_id for line in lines if line.entity_id is not None)
        # Lines that failed with an unexpected error: only the first is logged with its traceback.
        unexpected_count = 0
        first_unexpected = None
        try:
            for line in lines:
                error = line.error
                if error is None and id_counts[line.entity_id] > 1:
                    error = f"duplicate id: {id_counts[line.entity_id]} lines have this id"
                if error is not None:
                    self.outcomes.fail(STATUS_REJECTED, line.line, error, line.entity_id)
                    continue
                try:
                    self._apply(line)
                except SoftTimeLimitExceeded:
                    raise
                except Exception as e:
                    reason = f"unexpected error: {type(e).__name__}: {e}"
                    if unexpected_count == 0:
                        logger.exception("Failed to apply hulk bulk edit %s line %s", self.bulk_import.pk, line.line)
                        first_unexpected = f"line {line.line}: {reason}"
                    unexpected_count += 1
                    self.outcomes.fail(STATUS_INVALID, line.line, reason, line.entity_id)
        finally:
            if unexpected_count > 1:
                logger.error(
                    "Hulk bulk edit %s: %s lines failed with an unexpected error; first: %s",
                    self.bulk_import.pk,
                    unexpected_count,
                    first_unexpected,
                )
        return True

    def _apply(self, line: _Line):
        entity_id = line.entity_id
        model = self.action.model
        with transaction.atomic():
            instance = model._default_manager.select_for_update().filter(pk=entity_id).first()
            if instance is None:
                self.outcomes.fail(STATUS_NOT_FOUND, line.line, f"no {model._meta.label} with this id", entity_id)
                return
            # The input is read after the row lock is taken, so it includes every change committed before.
            current_input = self.action.job.build_input(instance)
            current_hash = None if current_input is None else compute_hawk_hash(current_input)
            if current_hash != instance.hawk_hash:
                model._default_manager.filter(pk=entity_id).update(**hash_change_values(current_hash))
                self.outcomes.fail(
                    STATUS_STALE,
                    line.line,
                    "stored hawk_hash was out of date with the current input; recomputed",
                    entity_id,
                )
                return
            if current_hash is None:
                self.outcomes.fail(STATUS_STALE, line.line, "current hawk_hash is empty", entity_id)
                return
            if current_hash != line.data["preconditions"]["hawk_hash"]:
                self.outcomes.fail(STATUS_STALE, line.line, "hawk_hash does not match the current input", entity_id)
                return
            serializer = self.action.serializer_class(data=line.data["fields"])
            if not serializer.is_valid():
                self.outcomes.fail(STATUS_INVALID, line.line, _serializer_errors(serializer.errors), entity_id)
                return
            values = serializer.validated_data
            changed = [name for name, value in values.items() if not self._stores_equal(model, name, value, instance)]
            if not changed:
                self.outcomes.skip.append({"id": entity_id, "status": STATUS_UNCHANGED})
                return
            previous = {name: self._represent(serializer, name, getattr(instance, name)) for name in changed}
            for name in changed:
                setattr(instance, name, values[name])
            instance.save(update_fields=changed)
            instance.refresh_from_db(fields=changed)
            updated = {name: self._represent(serializer, name, getattr(instance, name)) for name in changed}
        self.outcomes.success.append({"id": entity_id, "status": STATUS_WRITTEN, "previous": previous, "updated": updated})

    @staticmethod
    def _stores_equal(model: typing.Type[models.Model], name: str, value, instance: models.Model) -> bool:
        """Whether ``value`` and the instance's current value are stored as the same database value."""
        field = model._meta.get_field(name)
        return field.get_db_prep_save(value, connection) == field.get_db_prep_save(getattr(instance, name), connection)

    @staticmethod
    def _represent(serializer: serializers.Serializer, name: str, value):
        if value is None:
            return None
        return serializer.fields[name].to_representation(value)


def write_run_skipped(bulk_import_id: int):
    """Lists every entity of a skipped bulk edit's file as ``run_skipped``.

    Ids come from each line that is a JSON object with a valid ``id``, first
    occurrence only, within the first ``HULK_BULK_EDIT_MAX_LINES`` lines.
    """
    try:
        for dataset in HulkBulkImportDataset.objects.filter(bulk_import_id=bulk_import_id):
            outcomes = _Outcomes()
            seen: typing.Set[int] = set()
            for _, raw in _read_lines(dataset, settings.HULK_BULK_EDIT_MAX_LINES):
                data, _error = _load_object(raw)
                entity_id = _entity_id(data.get("id")) if data is not None else None
                if entity_id is None or entity_id in seen:
                    continue
                seen.add(entity_id)
                outcomes.skip.append({"id": entity_id, "status": STATUS_RUN_SKIPPED})
            _save_outcomes(dataset, outcomes)
    except Exception:
        logger.exception("Failed to write run_skipped results for hulk bulk edit: %s", bulk_import_id)
