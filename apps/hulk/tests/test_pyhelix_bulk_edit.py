"""
Tests for pyhelix's ``HelixClient.trigger_hulk_bulk_edit``: its requests go
through ``httpx.MockTransport`` to the Django test client, so the real
``triggerHulkBulkEdit`` mutation answers them.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from unittest.mock import patch

import httpx
from django.contrib.auth.models import Permission
from pyhelix.api.api import HelixClient, HelixEndpoint, HulkBulkImportBusyError
from pyhelix.constants import HULK_BULK_EDIT_TRIGGER_ACTION

from apps.hulk.models import HulkBulkImport, HulkBulkImportDataset
from apps.users.enums import USER_ROLE
from utils.tests import HelixGraphQLTestCase, create_user_with_role

NAME = "hawk:fill_pcode:flush:2026-12-04T10:00:00Z"
EDIT_CONTENT = (
    b'{"id":123,"fields":{"pcode":"NP0301","hawk_processing_needed":false,"hawk_version":1},'
    b'"preconditions":{"hawk_hash":"9f2c"}}\n'
)


class TestPyhelixTriggerHulkBulkEdit(HelixGraphQLTestCase):
    def setUp(self):
        self.user = create_user_with_role(USER_ROLE.GUEST.name)
        self.requests = []
        self.helix = HelixClient(HelixEndpoint(base_domain="http://helix.test", email="hawk@idmc.ch", password="x"))
        self.helix._client = httpx.Client(transport=httpx.MockTransport(self._to_django))
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.edit_file = Path(tmp.name) / "edit.jsonl"
        self.edit_file.write_bytes(EDIT_CONTENT)

    def _to_django(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        response = self._client.generic(
            "POST",
            request.url.path,
            request.read(),
            content_type=request.headers["content-type"],
        )
        return httpx.Response(
            response.status_code,
            content=response.content,
            headers={"content-type": response["Content-Type"]},
        )

    def _grant_hawk_perms(self):
        self.user.user_permissions.add(
            *Permission.objects.filter(
                content_type__app_label="hulk",
                codename__in=["trigger_hulkbulkedit", "bulk_edit_fill_pcode", "bulk_edit_fill_event_narrative"],
            )
        )
        self.force_login(self.user)

    def _trigger(self, trigger_action="FILL_PCODE", name=NAME):
        with patch("apps.hulk.tasks.process_hulk_bulk_import.apply_async"), self.captureOnCommitCallbacks(execute=True):
            return self.helix.trigger_hulk_bulk_edit(self.edit_file, trigger_action=trigger_action, name=name)

    def test_creates_a_bulk_edit_run(self):
        self._grant_hawk_perms()
        bulk_id = self._trigger()

        bulk = HulkBulkImport.objects.get(pk=bulk_id)
        self.assertEqual(bulk.name, NAME)
        self.assertEqual(bulk.trigger_action, HulkBulkImport.HULK_BULK_EDIT_TRIGGER_ACTION.FILL_PCODE)
        dataset = bulk.datasets.get()
        self.assertEqual(dataset.import_type, HulkBulkImportDataset.HULK_BULK_IMPORT_DATASET_IMPORT_TYPE.FIGURE_LOCATION)
        with dataset.import_file.open("rb") as f:
            self.assertEqual(f.read(), EDIT_CONTENT)

    def test_accepts_the_pyhelix_enum(self):
        self._grant_hawk_perms()
        bulk_id = self._trigger(
            trigger_action=HULK_BULK_EDIT_TRIGGER_ACTION.FILL_EVENT_NARRATIVE,
            name="hawk:fill_event_narrative:flush:2026-12-04T10:00:00Z",
        )
        bulk = HulkBulkImport.objects.get(pk=bulk_id)
        self.assertEqual(bulk.trigger_action, HulkBulkImport.HULK_BULK_EDIT_TRIGGER_ACTION.FILL_EVENT_NARRATIVE)

    def test_sends_the_request_hawk_sends(self):
        self._grant_hawk_perms()
        self._trigger()

        (request,) = self.requests
        self.assertEqual(str(request.url), "http://helix.test/graphql")
        body = request.read()
        self.assertIn(b'name="map"\r\n\r\n' + json.dumps({"0": ["variables.data.editFile"]}).encode(), body)
        self.assertIn(f'name="0"; filename="{NAME}.jsonl"'.encode(), body)
        self.assertIn(b"Content-Type: application/x-jsonlines\r\n\r\n" + EDIT_CONTENT, body)
        operations_part = body.split(b'name="operations"\r\n\r\n', 1)[1].split(b"\r\n--", 1)[0]
        operations = json.loads(operations_part)
        self.assertIn("triggerHulkBulkEdit(data: $data)", operations["query"])
        self.assertEqual(
            operations["variables"],
            {"data": {"name": NAME, "triggerAction": "FILL_PCODE", "editFile": None}},
        )

    def test_busy_helix_raises_busy_error(self):
        self._grant_hawk_perms()
        HulkBulkImport.objects.create(created_by=self.user)
        with self.assertRaisesMessage(HulkBulkImportBusyError, "already pending or in progress"):
            self._trigger()
        self.assertEqual(HulkBulkImport.objects.count(), 1)

    def test_other_rejection_raises_runtime_error(self):
        self._grant_hawk_perms()
        with self.assertRaises(RuntimeError) as ctx:
            self._trigger(name="x" * 256)
        self.assertNotIsInstance(ctx.exception, HulkBulkImportBusyError)
        self.assertIn("triggerHulkBulkEdit rejected", str(ctx.exception))

    def test_graphql_error_raises_runtime_error(self):
        # Not logged in: the permission check answers with a GraphQL error.
        with self.assertRaisesMessage(RuntimeError, "triggerHulkBulkEdit graphql errors"):
            self._trigger()
        self.assertFalse(HulkBulkImport.objects.exists())

    def test_missing_file_raises_before_sending(self):
        with self.assertRaises(FileNotFoundError):
            self.helix.trigger_hulk_bulk_edit(
                self.edit_file.with_name("missing.jsonl"), trigger_action="FILL_PCODE", name=NAME
            )
        self.assertEqual(self.requests, [])

    def test_unknown_trigger_action_raises_before_sending(self):
        with self.assertRaises(ValueError):
            self.helix.trigger_hulk_bulk_edit(self.edit_file, trigger_action="fill_pcode", name=NAME)
        self.assertEqual(self.requests, [])
