"""
Tests for the bulk edit worker (``process_hulk_bulk_import`` on a run with a
``trigger_action``): per-line structural checks, the per-entity stale check and
write, and the outcome files.
"""

from __future__ import annotations

import datetime
import json
import typing
from unittest.mock import patch

from celery.exceptions import SoftTimeLimitExceeded
from django.core.files.base import ContentFile
from django.test import override_settings
from django.utils import timezone

from apps.crisis.models import Crisis
from apps.entry.models import FigureLocation
from apps.event.models import Event
from apps.hawk.jobs import FILL_EVENT_NARRATIVE, FILL_PCODE, HAWK_JOBS, compute_hawk_hash
from apps.hulk.bulk import edit as bulk_edit
from apps.hulk.bulk.edit import BULK_EDIT_ACTIONS, HulkBulkEditHandler
from apps.hulk.models import HulkBulkImport, HulkBulkImportDataset
from apps.hulk.tasks import process_hulk_bulk_import
from apps.users.enums import USER_ROLE
from utils.factories import CountryFactory, EventFactory, FigureLocationFactory
from utils.tests import HelixTestCase, create_user_with_role

PAST = timezone.make_aware(datetime.datetime(2020, 1, 1))
TRIGGER_ACTION = HulkBulkImport.HULK_BULK_EDIT_TRIGGER_ACTION
IMPORT_TYPE = HulkBulkImportDataset.HULK_BULK_IMPORT_DATASET_IMPORT_TYPE
STATUS = HulkBulkImport.HULK_BULK_IMPORT_STATUS


def _line(entity_id, fields, hawk_hash) -> str:
    return json.dumps({"id": entity_id, "fields": fields, "preconditions": {"hawk_hash": hawk_hash}})


def _read_jsonl(field_file) -> typing.List[dict]:
    if not field_file:
        return []
    with field_file.open("rb") as f:
        return [json.loads(line) for line in f.read().splitlines() if line.strip()]


class BulkEditTestMixin:
    def setUp(self):
        self.user = create_user_with_role(USER_ROLE.ADMIN.name)
        self.nepal = CountryFactory.create(iso2="NP", iso3="NPL")

    def _run(self, trigger_action, lines: typing.List[str]) -> HulkBulkImport:
        bulk = HulkBulkImport.objects.create(created_by=self.user, trigger_action=trigger_action, name="hawk:test")
        dataset = HulkBulkImportDataset.objects.create(
            bulk_import=bulk,
            import_type=BULK_EDIT_ACTIONS[trigger_action].import_type,
        )
        dataset.import_file.save("edit.jsonl", ContentFile("".join(line + "\n" for line in lines).encode()), save=True)
        process_hulk_bulk_import(bulk.pk)
        bulk.refresh_from_db()
        return bulk

    def _outcomes(self, bulk):
        dataset = bulk.datasets.get()
        return {
            "success": _read_jsonl(dataset.success_file),
            "failure": _read_jsonl(dataset.failure_file),
            "skip": _read_jsonl(dataset.skip_file),
            "counts": (dataset.success_count, dataset.failure_count, dataset.skip_count),
        }

    def _location(self, **kwargs):
        data = dict(lat=27.7, lon=85.3, country_code="NP")
        data.update(kwargs)
        location = FigureLocationFactory.create(**data)
        location.refresh_from_db()
        return location


class TestFillPcodeBulkEdit(BulkEditTestMixin, HelixTestCase):
    def _fields(self, **kwargs):
        fields = {
            "pcode": "NP0301",
            "pcode_source": "OCHA_COD",
            "pcode_accuracy": "ADM2",
            "hawk_processing_needed": False,
            "hawk_version": 1,
        }
        fields.update(kwargs)
        return fields

    def test_allowlist_is_the_job_output_plus_bookkeeping(self):
        for trigger_action, job_name in [
            (TRIGGER_ACTION.FILL_PCODE, FILL_PCODE),
            (TRIGGER_ACTION.FILL_EVENT_NARRATIVE, FILL_EVENT_NARRATIVE),
        ]:
            with self.subTest(trigger_action=trigger_action):
                action = BULK_EDIT_ACTIONS[trigger_action]
                expected = set(HAWK_JOBS[job_name].output_fields) | {"hawk_processing_needed", "hawk_version"}
                self.assertEqual(action.allowed_fields, frozenset(expected))
                self.assertEqual(set(action.serializer_class().fields), expected)

    def test_written_with_change_record(self):
        location = self._location()
        self.assertTrue(location.hawk_processing_needed)
        hawk_hash = location.hawk_hash
        self.assertIsNotNone(hawk_hash)

        bulk = self._run(TRIGGER_ACTION.FILL_PCODE, [_line(location.pk, self._fields(), hawk_hash)])

        self.assertEqual(bulk.status, STATUS.COMPLETED)
        outcomes = self._outcomes(bulk)
        self.assertEqual(outcomes["counts"], (1, 0, 0))
        self.assertEqual(
            outcomes["success"],
            [
                {
                    "id": location.pk,
                    "status": "written",
                    "previous": {
                        "pcode": None,
                        "pcode_source": None,
                        "pcode_accuracy": None,
                        "hawk_processing_needed": True,
                        "hawk_version": None,
                    },
                    "updated": {
                        "pcode": "NP0301",
                        "pcode_source": "OCHA_COD",
                        "pcode_accuracy": "ADM2",
                        "hawk_processing_needed": False,
                        "hawk_version": 1,
                    },
                }
            ],
        )
        location.refresh_from_db()
        self.assertEqual(location.pcode, "NP0301")
        self.assertEqual(location.pcode_source, "OCHA_COD")
        self.assertEqual(location.pcode_accuracy, FigureLocation.PCODE_ACCURACY.ADM2)
        self.assertEqual(location.hawk_version, 1)
        # The write does not flag the entity again.
        self.assertFalse(location.hawk_processing_needed)
        self.assertEqual(location.hawk_hash, hawk_hash)

    def test_change_record_lists_only_changed_fields(self):
        location = self._location(pcode="NP0301", pcode_source="OCHA_COD")
        bulk = self._run(
            TRIGGER_ACTION.FILL_PCODE,
            [_line(location.pk, self._fields(pcode_source="GADM"), location.hawk_hash)],
        )
        record = self._outcomes(bulk)["success"][0]
        self.assertEqual(
            set(record["previous"]), {"pcode_source", "pcode_accuracy", "hawk_processing_needed", "hawk_version"}
        )
        self.assertEqual(record["previous"]["pcode_source"], "OCHA_COD")
        self.assertEqual(record["updated"]["pcode_source"], "GADM")

    def test_unchanged(self):
        location = self._location()
        line = _line(location.pk, self._fields(), location.hawk_hash)
        self._run(TRIGGER_ACTION.FILL_PCODE, [line])
        HulkBulkImport.objects.update(status=STATUS.COMPLETED)

        bulk = self._run(TRIGGER_ACTION.FILL_PCODE, [line])
        outcomes = self._outcomes(bulk)
        self.assertEqual(outcomes["counts"], (0, 0, 1))
        self.assertEqual(outcomes["skip"], [{"id": location.pk, "status": "unchanged"}])

    def test_stale_hash_writes_nothing(self):
        location = self._location()
        bulk = self._run(TRIGGER_ACTION.FILL_PCODE, [_line(location.pk, self._fields(), "0" * 64)])
        self.assertEqual(bulk.status, STATUS.COMPLETED)
        outcomes = self._outcomes(bulk)
        self.assertEqual(outcomes["counts"], (0, 1, 0))
        self.assertEqual(len(outcomes["failure"]), 1)
        failure = outcomes["failure"][0]
        self.assertEqual((failure["id"], failure["line"], failure["status"]), (location.pk, 1, "stale"))
        self.assertIn("hawk_hash", failure["reason"])
        location.refresh_from_db()
        self.assertIsNone(location.pcode)
        self.assertIsNone(location.hawk_version)
        self.assertTrue(location.hawk_processing_needed)

    def test_stale_when_current_hash_is_null(self):
        location = self._location(lat=95)
        self.assertIsNone(location.hawk_hash)
        bulk = self._run(TRIGGER_ACTION.FILL_PCODE, [_line(location.pk, self._fields(), "0" * 64)])
        failure = self._outcomes(bulk)["failure"][0]
        self.assertEqual(failure["status"], "stale")
        location.refresh_from_db()
        self.assertIsNone(location.pcode)

    def test_stale_when_the_input_changed_without_a_hash_update(self):
        location = self._location()
        pushed_hash = location.hawk_hash
        FigureLocation.objects.filter(pk=location.pk).update(
            hawk_processing_needed=False, hawk_last_sent=PAST, hawk_request_count=3
        )
        # Country codes are not tracked by the hash bookkeeping.
        self.nepal.iso3 = "NPX"
        self.nepal.save()
        self.assertEqual(FigureLocation.objects.get(pk=location.pk).hawk_hash, pushed_hash)

        bulk = self._run(TRIGGER_ACTION.FILL_PCODE, [_line(location.pk, self._fields(), pushed_hash)])

        outcomes = self._outcomes(bulk)
        self.assertEqual(outcomes["counts"], (0, 1, 0))
        self.assertEqual(outcomes["failure"][0]["status"], "stale")
        self.assertIn("hawk_hash", outcomes["failure"][0]["reason"])
        location.refresh_from_db()
        self.assertIsNone(location.pcode)
        self.assertEqual(location.hawk_hash, compute_hawk_hash({"lat": 27.7, "lon": 85.3, "country_code": "NPX"}))
        self.assertTrue(location.hawk_processing_needed)
        self.assertIsNone(location.hawk_last_sent)
        self.assertEqual(location.hawk_request_count, 0)

    def test_stale_when_the_input_became_invalid_without_a_hash_update(self):
        location = self._location()
        pushed_hash = location.hawk_hash
        FigureLocation.objects.filter(pk=location.pk).update(lat=95)

        bulk = self._run(TRIGGER_ACTION.FILL_PCODE, [_line(location.pk, self._fields(), pushed_hash)])

        self.assertEqual(self._outcomes(bulk)["failure"][0]["status"], "stale")
        location.refresh_from_db()
        self.assertIsNone(location.pcode)
        self.assertIsNone(location.hawk_hash)
        self.assertFalse(location.hawk_processing_needed)

    def test_unexpected_errors_log_one_traceback_and_a_summary(self):
        broken = [self._location() for _ in range(3)]
        broken_ids = {location.pk for location in broken}
        original_save = FigureLocation.save

        def save(instance, *args, **kwargs):
            if instance.pk in broken_ids:
                raise RuntimeError(f"boom {instance.pk}")
            return original_save(instance, *args, **kwargs)

        with patch.object(FigureLocation, "save", autospec=True, side_effect=save), patch.object(
            bulk_edit, "logger"
        ) as logger:
            bulk = self._run(
                TRIGGER_ACTION.FILL_PCODE,
                [_line(location.pk, self._fields(), location.hawk_hash) for location in broken],
            )
        self.assertEqual(self._outcomes(bulk)["counts"], (0, 3, 0))
        self.assertEqual(logger.exception.call_count, 1)
        self.assertEqual(logger.error.call_count, 1)
        summary = logger.error.call_args[0][0] % logger.error.call_args[0][1:]
        self.assertIn("3", summary)
        self.assertIn(f"boom {broken[0].pk}", summary)

    def test_one_unexpected_error_logs_no_summary(self):
        location = self._location()
        with patch.object(HulkBulkEditHandler, "_apply", side_effect=RuntimeError("boom")), patch.object(
            bulk_edit, "logger"
        ) as logger:
            self._run(TRIGGER_ACTION.FILL_PCODE, [_line(location.pk, self._fields(), location.hawk_hash)])
        self.assertEqual(logger.exception.call_count, 1)
        self.assertEqual(logger.error.call_count, 0)

    def test_not_found(self):
        bulk = self._run(TRIGGER_ACTION.FILL_PCODE, [_line(2147483647, self._fields(), "0" * 64)])
        failure = self._outcomes(bulk)["failure"][0]
        self.assertEqual((failure["id"], failure["line"], failure["status"]), (2147483647, 1, "not_found"))

    def test_invalid_field_values(self):
        location = self._location()
        cases = [
            ("pcode_accuracy", "ADM9"),
            ("pcode_accuracy", 2),
            ("pcode", "x" * 65),
            ("pcode_source", "x" * 257),
            ("hawk_version", 0),
            ("hawk_processing_needed", None),
        ]
        for field, value in cases:
            with self.subTest(field=field, value=value):
                HulkBulkImport.objects.update(status=STATUS.COMPLETED)
                bulk = self._run(
                    TRIGGER_ACTION.FILL_PCODE,
                    [_line(location.pk, self._fields(**{field: value}), location.hawk_hash)],
                )
                outcomes = self._outcomes(bulk)
                self.assertEqual(outcomes["counts"], (0, 1, 0))
                failure = outcomes["failure"][0]
                self.assertEqual(failure["status"], "invalid")
                self.assertIn(field, failure["reason"])
                location.refresh_from_db()
                self.assertIsNone(location.pcode)
                self.assertTrue(location.hawk_processing_needed)

    def test_rejected_lines(self):
        location = self._location()
        valid = _line(location.pk, self._fields(), location.hawk_hash)
        cases = [
            ("not json", "invalid JSON", None),
            ("[1, 2]", "not a JSON object", None),
            (json.dumps({"id": 900005, "fields": {"pcode": "x"}}), "preconditions", 900005),
            (
                json.dumps({"id": 900004, "fields": {"pcode": "x"}, "preconditions": {"hawk_hash": "h"}, "extra": 1}),
                "extra",
                900004,
            ),
            (json.dumps({"id": True, "fields": {"pcode": "x"}, "preconditions": {"hawk_hash": "h"}}), "id", None),
            (json.dumps({"id": 0, "fields": {"pcode": "x"}, "preconditions": {"hawk_hash": "h"}}), "id", None),
            (json.dumps({"id": 2147483648, "fields": {"pcode": "x"}, "preconditions": {"hawk_hash": "h"}}), "id", None),
            (json.dumps({"id": "5", "fields": {"pcode": "x"}, "preconditions": {"hawk_hash": "h"}}), "id", None),
            (_line(900006, {}, "h"), "fields", 900006),
            (_line(900007, ["pcode"], "h"), "fields", 900007),
            (_line(900008, {"pcode": "x", "lat": 1, "name": "n"}, "h"), "lat, name", 900008),
            (json.dumps({"id": 900009, "fields": {"pcode": "x"}, "preconditions": {}}), "hawk_hash", 900009),
            (
                json.dumps(
                    {"id": 900010, "fields": {"pcode": "x"}, "preconditions": {"hawk_hash": "h", "modified_at": "x"}}
                ),
                "hawk_hash",
                900010,
            ),
            (json.dumps({"id": 900011, "fields": {"pcode": "x"}, "preconditions": {"hawk_hash": 1}}), "hawk_hash", 900011),
        ]
        lines = [case[0] for case in cases] + ["", valid]
        bulk = self._run(TRIGGER_ACTION.FILL_PCODE, lines)

        self.assertEqual(bulk.status, STATUS.COMPLETED)
        outcomes = self._outcomes(bulk)
        self.assertEqual(outcomes["counts"], (1, len(cases), 0))
        self.assertEqual(outcomes["success"][0]["id"], location.pk)
        failures = outcomes["failure"]
        self.assertEqual(len(failures), len(cases))
        for line_no, (failure, (_, reason, entity_id)) in enumerate(zip(failures, cases), start=1):
            with self.subTest(line=line_no):
                self.assertEqual(failure["line"], line_no)
                self.assertEqual(failure["status"], "rejected")
                self.assertIn(reason, failure["reason"])
                self.assertEqual(failure.get("id"), entity_id)

    def test_off_allowlist_reason_names_the_fields(self):
        location = self._location()
        bulk = self._run(
            TRIGGER_ACTION.FILL_PCODE,
            [_line(location.pk, self._fields(event_narrative_hawk="x", hawk_hash="y"), location.hawk_hash)],
        )
        failure = self._outcomes(bulk)["failure"][0]
        self.assertEqual(failure["status"], "rejected")
        self.assertIn("event_narrative_hawk, hawk_hash", failure["reason"])
        location.refresh_from_db()
        self.assertIsNone(location.pcode)

    def test_duplicate_ids_reject_every_line_of_that_id(self):
        duplicated = self._location()
        other = self._location()
        lines = [
            _line(duplicated.pk, self._fields(), duplicated.hawk_hash),
            _line(other.pk, self._fields(), other.hawk_hash),
            _line(duplicated.pk, self._fields(pcode="NP0302"), duplicated.hawk_hash),
            json.dumps({"id": duplicated.pk, "fields": {}}),
        ]
        bulk = self._run(TRIGGER_ACTION.FILL_PCODE, lines)
        outcomes = self._outcomes(bulk)
        self.assertEqual(outcomes["counts"], (1, 3, 0))
        self.assertEqual(outcomes["success"][0]["id"], other.pk)
        self.assertEqual(
            [(f["line"], f["id"], f["status"]) for f in outcomes["failure"]],
            [
                (1, duplicated.pk, "rejected"),
                (3, duplicated.pk, "rejected"),
                (4, duplicated.pk, "rejected"),
            ],
        )
        self.assertIn("duplicate", outcomes["failure"][0]["reason"])
        duplicated.refresh_from_db()
        self.assertIsNone(duplicated.pcode)

    def test_unexpected_error_for_one_entity_does_not_stop_the_run(self):
        broken = self._location()
        other = self._location()
        original_save = FigureLocation.save

        def save(instance, *args, **kwargs):
            if instance.pk == broken.pk:
                raise RuntimeError("boom")
            return original_save(instance, *args, **kwargs)

        with patch.object(FigureLocation, "save", autospec=True, side_effect=save):
            bulk = self._run(
                TRIGGER_ACTION.FILL_PCODE,
                [
                    _line(broken.pk, self._fields(), broken.hawk_hash),
                    _line(other.pk, self._fields(), other.hawk_hash),
                ],
            )
        self.assertEqual(bulk.status, STATUS.COMPLETED)
        outcomes = self._outcomes(bulk)
        self.assertEqual(outcomes["counts"], (1, 1, 0))
        self.assertEqual(outcomes["failure"][0]["status"], "invalid")
        self.assertIn("boom", outcomes["failure"][0]["reason"])
        self.assertEqual(outcomes["success"][0]["id"], other.pk)

    def test_time_limit_fails_the_run(self):
        location = self._location()
        with patch.object(HulkBulkEditHandler, "_apply", side_effect=SoftTimeLimitExceeded()):
            bulk = self._run(TRIGGER_ACTION.FILL_PCODE, [_line(location.pk, self._fields(), location.hawk_hash)])
        self.assertEqual(bulk.status, STATUS.FAILED)

    @override_settings(HULK_BULK_EDIT_MAX_LINES=2)
    def test_over_max_lines_fails_the_run(self):
        location = self._location()
        line = _line(location.pk, self._fields(), location.hawk_hash)
        bulk = self._run(TRIGGER_ACTION.FILL_PCODE, [line, "", "{}", "{}"])
        self.assertEqual(bulk.status, STATUS.FAILED)
        outcomes = self._outcomes(bulk)
        self.assertEqual(outcomes["counts"], (0, 1, 0))
        self.assertEqual(len(outcomes["failure"]), 1)
        self.assertEqual(outcomes["failure"][0]["status"], "rejected")
        self.assertIn("HULK_BULK_EDIT_MAX_LINES", outcomes["failure"][0]["reason"])
        location.refresh_from_db()
        self.assertIsNone(location.pcode)

    @override_settings(HULK_BULK_EDIT_MAX_LINES=3)
    def test_over_max_lines_stops_reading_at_the_limit(self):
        location = self._location()
        consumed = []
        iter_lines = bulk_edit._iter_lines

        def counting_iter_lines(f):
            for item in iter_lines(f):
                consumed.append(item[0])
                yield item

        with patch.object(bulk_edit, "_iter_lines", counting_iter_lines):
            bulk = self._run(TRIGGER_ACTION.FILL_PCODE, ["{}"] * 100_000)

        self.assertEqual(bulk.status, STATUS.FAILED)
        outcomes = self._outcomes(bulk)
        self.assertEqual(outcomes["counts"], (0, 1, 0))
        self.assertIn("HULK_BULK_EDIT_MAX_LINES", outcomes["failure"][0]["reason"])
        self.assertEqual(consumed, [1, 2, 3, 4])
        location.refresh_from_db()
        self.assertIsNone(location.pcode)

    def test_iter_lines_reads_one_line_at_a_time(self):
        lines = bulk_edit._iter_lines(iter([b"{}\n", b"  \n", b' {"id": 1}\r\n']))
        self.assertEqual(next(lines), (1, b"{}"))
        self.assertEqual(list(lines), [(3, b'{"id": 1}')])

    @override_settings(HULK_BULK_EDIT_MAX_LINES=2)
    def test_at_max_lines_runs(self):
        location = self._location()
        line = _line(location.pk, self._fields(), location.hawk_hash)
        bulk = self._run(TRIGGER_ACTION.FILL_PCODE, [line, "", "{}"])
        self.assertEqual(bulk.status, STATUS.COMPLETED)
        self.assertEqual(self._outcomes(bulk)["counts"], (1, 1, 0))

    def test_stale_pending_run_is_skipped_with_run_skipped_lines(self):
        location = self._location()
        other = self._location()
        bulk = HulkBulkImport.objects.create(created_by=self.user, trigger_action=TRIGGER_ACTION.FILL_PCODE)
        dataset = HulkBulkImportDataset.objects.create(bulk_import=bulk, import_type=IMPORT_TYPE.FIGURE_LOCATION)
        lines = [
            _line(location.pk, self._fields(), location.hawk_hash),
            "not json",
            json.dumps({"id": other.pk}),
            _line(location.pk, self._fields(), location.hawk_hash),
            json.dumps({"id": 0}),
        ]
        dataset.import_file.save("edit.jsonl", ContentFile("\n".join(lines).encode()), save=True)
        HulkBulkImport.objects.filter(pk=bulk.pk).update(
            created_at=timezone.now() - datetime.timedelta(minutes=HulkBulkImport.WAIT_TIME_THRESHOLD_IN_MINUTES + 1),
        )

        process_hulk_bulk_import(bulk.pk)

        bulk.refresh_from_db()
        self.assertEqual(bulk.status, STATUS.SKIPPED)
        outcomes = self._outcomes(bulk)
        self.assertEqual(outcomes["counts"], (0, 0, 2))
        self.assertEqual(
            outcomes["skip"],
            [{"id": location.pk, "status": "run_skipped"}, {"id": other.pk, "status": "run_skipped"}],
        )
        location.refresh_from_db()
        self.assertIsNone(location.pcode)

    @override_settings(HULK_BULK_EDIT_MAX_LINES=2)
    def test_run_skipped_lists_ids_up_to_the_line_limit(self):
        bulk = HulkBulkImport.objects.create(created_by=self.user, trigger_action=TRIGGER_ACTION.FILL_PCODE)
        dataset = HulkBulkImportDataset.objects.create(bulk_import=bulk, import_type=IMPORT_TYPE.FIGURE_LOCATION)
        lines = [json.dumps({"id": entity_id}) for entity_id in [11, 12, 13]]
        dataset.import_file.save("edit.jsonl", ContentFile("\n\n".join(lines).encode()), save=True)

        bulk_edit.write_run_skipped(bulk.pk)

        outcomes = self._outcomes(bulk)
        self.assertEqual(outcomes["skip"], [{"id": 11, "status": "run_skipped"}, {"id": 12, "status": "run_skipped"}])

    def test_skipping_a_classic_import_writes_no_files(self):
        bulk = HulkBulkImport.objects.create(created_by=self.user)
        dataset = HulkBulkImportDataset.objects.create(bulk_import=bulk, import_type=IMPORT_TYPE.EVENT)
        dataset.import_file.save("events.jsonl", ContentFile(b'{"uuid": "x"}\n'), save=True)
        HulkBulkImport.objects.filter(pk=bulk.pk).update(
            created_at=timezone.now() - datetime.timedelta(minutes=HulkBulkImport.WAIT_TIME_THRESHOLD_IN_MINUTES + 1),
        )
        process_hulk_bulk_import(bulk.pk)
        dataset.refresh_from_db()
        self.assertFalse(dataset.skip_file)
        self.assertIsNone(dataset.skip_count)


class TestFillEventNarrativeBulkEdit(BulkEditTestMixin, HelixTestCase):
    def _event(self):
        event = EventFactory.create(
            name="Flood",
            event_type=Crisis.CRISIS_TYPE.DISASTER.value,
            start_date=datetime.date(2024, 1, 2),
            end_date=datetime.date(2024, 2, 3),
            event_narrative="Narrative",
            countries=[self.nepal],
        )
        Event.objects.filter(pk=event.pk).update(modified_at=PAST)
        return Event.objects.get(pk=event.pk)

    def _fields(self, **kwargs):
        fields = {"event_narrative_hawk": "  Hawk narrative\n", "hawk_processing_needed": False, "hawk_version": 3}
        fields.update(kwargs)
        return fields

    def test_written_keeps_modified_at(self):
        event = self._event()
        self.assertTrue(event.hawk_processing_needed)
        hawk_hash = event.hawk_hash
        self.assertIsNotNone(hawk_hash)

        bulk = self._run(TRIGGER_ACTION.FILL_EVENT_NARRATIVE, [_line(event.pk, self._fields(), hawk_hash)])

        self.assertEqual(bulk.status, STATUS.COMPLETED)
        outcomes = self._outcomes(bulk)
        self.assertEqual(outcomes["counts"], (1, 0, 0))
        self.assertEqual(
            outcomes["success"][0],
            {
                "id": event.pk,
                "status": "written",
                "previous": {"event_narrative_hawk": None, "hawk_processing_needed": True, "hawk_version": None},
                "updated": {
                    "event_narrative_hawk": "  Hawk narrative\n",
                    "hawk_processing_needed": False,
                    "hawk_version": 3,
                },
            },
        )
        event.refresh_from_db()
        self.assertEqual(event.event_narrative_hawk, "  Hawk narrative\n")
        self.assertEqual(event.event_narrative, "Narrative")
        self.assertEqual(event.hawk_version, 3)
        self.assertEqual(event.modified_at, PAST)
        self.assertFalse(event.hawk_processing_needed)
        self.assertEqual(event.hawk_hash, hawk_hash)

    def test_stale_leaves_the_flag_set(self):
        event = self._event()
        bulk = self._run(TRIGGER_ACTION.FILL_EVENT_NARRATIVE, [_line(event.pk, self._fields(), "0" * 64)])
        self.assertEqual(self._outcomes(bulk)["failure"][0]["status"], "stale")
        event.refresh_from_db()
        self.assertTrue(event.hawk_processing_needed)
        self.assertIsNone(event.event_narrative_hawk)

    def test_stale_when_countries_changed_without_a_hash_update(self):
        event = self._event()
        pushed_hash = event.hawk_hash
        bangladesh = CountryFactory.create(iso2="BD", iso3="BGD")
        # A through-row insert skips m2m_changed.
        Event.countries.through.objects.create(event=event, country=bangladesh)

        bulk = self._run(TRIGGER_ACTION.FILL_EVENT_NARRATIVE, [_line(event.pk, self._fields(), pushed_hash)])

        self.assertEqual(self._outcomes(bulk)["failure"][0]["status"], "stale")
        event.refresh_from_db()
        self.assertIsNone(event.event_narrative_hawk)
        self.assertTrue(event.hawk_processing_needed)
        self.assertEqual(event.hawk_hash, compute_hawk_hash(HAWK_JOBS[FILL_EVENT_NARRATIVE].build_input(event)))
        self.assertNotEqual(event.hawk_hash, pushed_hash)
        self.assertEqual(event.modified_at, PAST)

    def test_change_record_shows_the_stored_value(self):
        event = self._event()
        html = "<div>Hawk</div> <p>narrative</p>"
        bulk = self._run(
            TRIGGER_ACTION.FILL_EVENT_NARRATIVE,
            [_line(event.pk, self._fields(event_narrative_hawk=html), event.hawk_hash)],
        )
        event.refresh_from_db()
        self.assertNotEqual(event.event_narrative_hawk, html)
        record = self._outcomes(bulk)["success"][0]
        self.assertEqual(record["updated"]["event_narrative_hawk"], event.event_narrative_hawk)

        # The same value again is unchanged: it compares in stored form.
        HulkBulkImport.objects.update(status=STATUS.COMPLETED)
        bulk = self._run(
            TRIGGER_ACTION.FILL_EVENT_NARRATIVE,
            [_line(event.pk, self._fields(event_narrative_hawk=html), event.hawk_hash)],
        )
        outcomes = self._outcomes(bulk)
        self.assertEqual(outcomes["counts"], (0, 0, 1))
        self.assertEqual(outcomes["skip"], [{"id": event.pk, "status": "unchanged"}])

    def test_pcode_fields_are_off_the_allowlist(self):
        event = self._event()
        bulk = self._run(TRIGGER_ACTION.FILL_EVENT_NARRATIVE, [_line(event.pk, {"pcode": "x"}, event.hawk_hash)])
        failure = self._outcomes(bulk)["failure"][0]
        self.assertEqual(failure["status"], "rejected")
        self.assertIn("pcode", failure["reason"])
