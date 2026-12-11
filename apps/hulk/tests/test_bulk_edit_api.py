"""
Tests for the ``triggerHulkBulkEdit`` mutation: Hawk's multipart request,
permissions, the size cap and the shared single-active-import lock.
"""

from __future__ import annotations

import datetime
import json
from io import BytesIO
from unittest.mock import patch

from django.contrib.auth.models import Permission
from django.core.files.uploadedfile import InMemoryUploadedFile, SimpleUploadedFile
from django.test import override_settings
from django.utils import timezone

from apps.hulk.models import HulkBulkImport, HulkBulkImportDataset
from apps.users.enums import USER_ROLE
from utils.tests import HelixGraphQLTestCase, create_user_with_role

# The request of hawk-server's apps/helix/pyhelix_writer.py.
HAWK_BULK_EDIT_MUTATION = """
mutation hawkTriggerHulkBulkEdit($data: HulkBulkEditInputType!) {
  triggerHulkBulkEdit(data: $data) { ok errors result { id status } }
}
"""

HAWK_NAME = "hawk:fill_pcode:flush:2026-12-04T10:00:00Z"

EDIT_LINE = {
    "id": 123,
    "fields": {
        "pcode": "NP0301",
        "pcode_source": "OCHA_COD",
        "pcode_accuracy": "ADM2",
        "hawk_processing_needed": False,
        "hawk_version": 1,
    },
    "preconditions": {"hawk_hash": "9f2c"},
}


def _edit_file_bytes(*lines) -> bytes:
    return "".join(json.dumps(line, separators=(",", ":")) + "\n" for line in lines).encode()


class TestTriggerHulkBulkEdit(HelixGraphQLTestCase):
    def setUp(self):
        self.user = create_user_with_role(USER_ROLE.GUEST.name)

    def _grant(self, user, *codenames):
        user.user_permissions.add(*Permission.objects.filter(content_type__app_label="hulk", codename__in=codenames))

    def _hawk_user(self):
        self._grant(self.user, "trigger_hulkbulkedit", "bulk_edit_fill_pcode", "bulk_edit_fill_event_narrative")
        return self.user

    def _post(self, *, name=HAWK_NAME, trigger_action="FILL_PCODE", content=None, upload=None):
        """The multipart request Hawk sends (pyhelix_writer.PyhelixHelixWriter._bulk_edit)."""
        if content is None:
            content = _edit_file_bytes(EDIT_LINE)
        if upload is None:
            upload = SimpleUploadedFile(f"{name}.jsonl", content, content_type="application/x-jsonlines")
        operations = {
            "query": HAWK_BULK_EDIT_MUTATION,
            "variables": {"data": {"name": name, "triggerAction": trigger_action, "editFile": None}},
        }
        return self._client.post(
            "/graphql",
            data={
                "operations": json.dumps(operations),
                "map": json.dumps({"0": ["variables.data.editFile"]}),
                "0": upload,
            },
        )

    def _result(self, response):
        return response.json()["data"]["triggerHulkBulkEdit"]

    def test_hawk_request_creates_run_and_enqueues_it(self):
        self.force_login(self._hawk_user())
        content = _edit_file_bytes(EDIT_LINE)
        with patch("apps.hulk.tasks.process_hulk_bulk_import.apply_async") as apply_async, self.captureOnCommitCallbacks(
            execute=True
        ):
            response = self._post(content=content)
        self.assertResponseNoErrors(response)
        result = self._result(response)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["result"]["status"], "PENDING")

        bulk = HulkBulkImport.objects.get(pk=result["result"]["id"])
        self.assertEqual(bulk.name, HAWK_NAME)
        self.assertEqual(bulk.trigger_action, HulkBulkImport.HULK_BULK_EDIT_TRIGGER_ACTION.FILL_PCODE)
        self.assertEqual(bulk.created_by, self.user)
        dataset = bulk.datasets.get()
        self.assertEqual(dataset.import_type, HulkBulkImportDataset.HULK_BULK_IMPORT_DATASET_IMPORT_TYPE.FIGURE_LOCATION)
        with dataset.import_file.open("rb") as f:
            self.assertEqual(f.read(), content)
        apply_async.assert_called_once_with(args=[bulk.pk], task_id=bulk.celery_task_id)

    def test_event_narrative_action_uses_event_dataset(self):
        self.force_login(self._hawk_user())
        with patch("apps.hulk.tasks.process_hulk_bulk_import.apply_async"), self.captureOnCommitCallbacks(execute=True):
            response = self._post(
                name="hawk:fill_event_narrative:flush:2026-12-04T10:00:00Z", trigger_action="FILL_EVENT_NARRATIVE"
            )
        result = self._result(response)
        self.assertTrue(result["ok"], result)
        bulk = HulkBulkImport.objects.get(pk=result["result"]["id"])
        self.assertEqual(bulk.trigger_action, HulkBulkImport.HULK_BULK_EDIT_TRIGGER_ACTION.FILL_EVENT_NARRATIVE)
        self.assertEqual(
            bulk.datasets.get().import_type,
            HulkBulkImportDataset.HULK_BULK_IMPORT_DATASET_IMPORT_TYPE.EVENT,
        )

    def test_trigger_action_is_exposed_on_the_run(self):
        self.force_login(self._hawk_user())
        with patch("apps.hulk.tasks.process_hulk_bulk_import.apply_async"), self.captureOnCommitCallbacks(execute=True):
            bulk_id = self._result(self._post())["result"]["id"]
        response = self.query("query ($id: ID!) { hulkBulkImport(id: $id) { triggerAction } }", variables={"id": bulk_id})
        self.assertResponseNoErrors(response)
        self.assertEqual(response.json()["data"]["hulkBulkImport"]["triggerAction"], "FILL_PCODE")

    def _assert_permission_denied(self, response):
        content = response.json()
        self.assertIsNone(content["data"]["triggerHulkBulkEdit"])
        self.assertIn("You do not have permission to perform this action", json.dumps(content["errors"]))
        self.assertFalse(HulkBulkImport.objects.exists())

    def test_requires_authentication(self):
        self._assert_permission_denied(self._post())

    def test_requires_bulk_edit_permission(self):
        self._grant(self.user, "bulk_edit_fill_pcode")
        self.force_login(self.user)
        self._assert_permission_denied(self._post())

    def test_bulk_import_permission_is_not_enough(self):
        self._grant(self.user, "trigger_hulkbulkimport", "bulk_edit_fill_pcode")
        self.force_login(self.user)
        self._assert_permission_denied(self._post())

    def test_requires_the_action_permission(self):
        self._grant(self.user, "trigger_hulkbulkedit", "bulk_edit_fill_event_narrative")
        self.force_login(self.user)
        response = self._post(trigger_action="FILL_PCODE")
        self._assert_permission_denied(response)
        self.assertIn("hulk.bulk_edit_fill_pcode", json.dumps(response.json()["errors"]))

    def test_does_not_require_bulk_import_permission(self):
        self._grant(self.user, "trigger_hulkbulkedit", "bulk_edit_fill_pcode")
        self.force_login(self.user)
        with patch("apps.hulk.tasks.process_hulk_bulk_import.apply_async"), self.captureOnCommitCallbacks(execute=True):
            result = self._result(self._post())
        self.assertTrue(result["ok"], result)

    @override_settings(HULK_BULK_EDIT_MAX_BYTES=100)
    def test_rejects_file_over_size_cap_without_reading_it(self):
        self.force_login(self._hawk_user())
        # A plain file object, so only the server side builds an InMemoryUploadedFile.
        upload = BytesIO(b"x" * 101)
        upload.name = "edit.jsonl"
        with patch.object(InMemoryUploadedFile, "read", side_effect=AssertionError("file was read")), patch.object(
            InMemoryUploadedFile, "chunks", side_effect=AssertionError("file was read")
        ), patch.object(InMemoryUploadedFile, "open", side_effect=AssertionError("file was read")):
            response = self._post(upload=upload)
        result = self._result(response)
        self.assertFalse(result["ok"], result)
        errors = json.dumps(result["errors"])
        self.assertIn("100", errors)
        self.assertIn("HULK_BULK_EDIT_MAX_BYTES", errors)
        self.assertFalse(HulkBulkImport.objects.exists())

    @override_settings(HULK_BULK_EDIT_MAX_BYTES=100)
    def test_accepts_file_at_size_cap(self):
        self.force_login(self._hawk_user())
        with patch("apps.hulk.tasks.process_hulk_bulk_import.apply_async"), self.captureOnCommitCallbacks(execute=True):
            result = self._result(self._post(content=b"x" * 100))
        self.assertTrue(result["ok"], result)

    def test_does_not_parse_the_file(self):
        self.force_login(self._hawk_user())
        with patch("apps.hulk.tasks.process_hulk_bulk_import.apply_async"), self.captureOnCommitCallbacks(execute=True):
            result = self._result(self._post(content=b"not json\n"))
        self.assertTrue(result["ok"], result)

    def test_busy_when_an_import_is_active(self):
        self.force_login(self._hawk_user())
        HulkBulkImport.objects.create(created_by=self.user)
        result = self._result(self._post())
        self.assertFalse(result["ok"], result)
        self.assertIn("already pending or in progress", json.dumps(result["errors"]))
        self.assertEqual(HulkBulkImport.objects.count(), 1)

    def test_busy_under_the_advisory_lock_recheck(self):
        self.force_login(self._hawk_user())
        HulkBulkImport.objects.create(created_by=self.user)
        with patch("apps.hulk.serializers.HulkBulkEditSerializer.validate", side_effect=lambda attrs: attrs):
            response = self._post()
        content = response.json()
        self.assertNotIn("errors", content)
        result = content["data"]["triggerHulkBulkEdit"]
        self.assertIsNotNone(result)
        self.assertIs(result["ok"], False)
        self.assertIsNone(result["result"])
        self.assertIn("already pending or in progress", json.dumps(result["errors"]))
        self.assertEqual(HulkBulkImport.objects.count(), 1)

    def test_stale_pending_bulk_edit_is_skipped_with_run_skipped_lines(self):
        self.force_login(self._hawk_user())
        stale = HulkBulkImport.objects.create(
            created_by=self.user,
            trigger_action=HulkBulkImport.HULK_BULK_EDIT_TRIGGER_ACTION.FILL_PCODE,
        )
        dataset = HulkBulkImportDataset.objects.create(
            bulk_import=stale,
            import_type=HulkBulkImportDataset.HULK_BULK_IMPORT_DATASET_IMPORT_TYPE.FIGURE_LOCATION,
        )
        dataset.import_file.save("edit.jsonl", SimpleUploadedFile("edit.jsonl", _edit_file_bytes(EDIT_LINE)), save=True)
        HulkBulkImport.objects.filter(pk=stale.pk).update(
            created_at=timezone.now() - datetime.timedelta(minutes=HulkBulkImport.WAIT_TIME_THRESHOLD_IN_MINUTES + 1),
        )
        with patch("apps.hulk.tasks.process_hulk_bulk_import.apply_async"), self.captureOnCommitCallbacks(execute=True):
            result = self._result(self._post())
        self.assertTrue(result["ok"], result)
        stale.refresh_from_db()
        self.assertEqual(stale.status, HulkBulkImport.HULK_BULK_IMPORT_STATUS.SKIPPED)
        dataset.refresh_from_db()
        self.assertEqual(dataset.skip_count, 1)
        with dataset.skip_file.open("rb") as f:
            self.assertEqual([json.loads(line) for line in f.read().splitlines()], [{"id": 123, "status": "run_skipped"}])

    def test_import_mutation_refuses_bulk_edit_dataset_type(self):
        self._grant(self.user, "trigger_hulkbulkimport")
        self.force_login(self.user)
        mutation = """
            mutation ($data: HulkBulkImportCreateInputType!) {
              triggerHulkBulkImport(data: $data) { ok errors }
            }
        """
        operations = {
            "query": mutation,
            "variables": {"data": {"datasets": [{"importType": "FIGURE_LOCATION", "importFile": None}]}},
        }
        response = self._client.post(
            "/graphql",
            data={
                "operations": json.dumps(operations),
                "map": json.dumps({"0": ["variables.data.datasets.0.importFile"]}),
                "0": SimpleUploadedFile("edit.jsonl", _edit_file_bytes(EDIT_LINE)),
            },
        )
        result = response.json()["data"]["triggerHulkBulkImport"]
        self.assertFalse(result["ok"], result)
        self.assertFalse(HulkBulkImport.objects.exists())
