"""
Tests for the ``create_hawk_user`` command: Hawk's Helix account, which may only run Hawk bulk edits.
"""

import json
import os
from io import StringIO
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth.models import Group, Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import override_settings

from apps.hawk.management.commands.create_hawk_user import HAWK_PERMISSIONS
from apps.users.enums import USER_ROLE
from apps.users.models import Portfolio, User
from utils.factories import EventFactory
from utils.tests import HelixGraphQLTestCase

PASSWORD_ENV = "TEST_HAWK_HELIX_PASSWORD"
PASSWORD = "hawk-password-1"
EMAIL = "ch.datainfo+hawk-bot@idmc.ch"

LOGIN_MUTATION = """
mutation ($email: String!, $password: String!) {
  login(data: {email: $email, password: $password}) { ok errors }
}
"""

BULK_EDIT_MUTATION = """
mutation ($data: HulkBulkEditInputType!) {
  triggerHulkBulkEdit(data: $data) { ok errors result { id status } }
}
"""

BULK_IMPORT_MUTATION = """
mutation ($data: HulkBulkImportCreateInputType!) {
  triggerHulkBulkImport(data: $data) { ok errors result { id } }
}
"""

UPDATE_EVENT_MUTATION = """
mutation ($input: EventUpdateInputType!) {
  updateEvent(data: $input) { ok errors result { id name } }
}
"""


def _run(password=PASSWORD, **options):
    out = StringIO()
    env = {} if password is None else {PASSWORD_ENV: password}
    with patch.dict(os.environ, env):
        if password is None:
            os.environ.pop(PASSWORD_ENV, None)
        call_command("create_hawk_user", password_env=PASSWORD_ENV, stdout=out, **options)
    return out.getvalue()


def _user_permissions(user):
    return {
        f"{app_label}.{codename}"
        for app_label, codename in user.user_permissions.values_list("content_type__app_label", "codename")
    }


class TestCreateHawkUser(HelixGraphQLTestCase):
    def test_creates_user_with_only_the_bulk_edit_permissions(self):
        output = _run()

        user = User.objects.get(email=EMAIL)
        self.assertIn("Created", output)
        self.assertEqual(user.username, EMAIL)
        self.assertTrue(user.is_active)
        self.assertFalse(user.is_staff)
        self.assertFalse(user.is_superuser)
        self.assertEqual(user.first_name, "Hawk")
        self.assertTrue(user.check_password(PASSWORD))
        self.assertEqual(_user_permissions(user), set(HAWK_PERMISSIONS))
        self.assertEqual(user.get_all_permissions(), set(HAWK_PERMISSIONS))
        # Every Helix user keeps a GUEST portfolio, which grants nothing.
        self.assertEqual(list(user.portfolios.values_list("role", flat=True)), [USER_ROLE.GUEST])
        self.assertEqual(list(user.groups.values_list("name", flat=True)), [USER_ROLE.GUEST.name])

    def test_default_email_is_the_hawk_bot_email_setting(self):
        self.assertEqual(settings.HAWK_BOT_EMAIL, "ch.datainfo+hawk-bot@idmc.ch")
        with override_settings(HAWK_BOT_EMAIL="hawk-bot-alpha@idmc.ch"):
            _run()
        self.assertEqual(User.objects.get().username, "hawk-bot-alpha@idmc.ch")

    def test_email_option(self):
        _run(email="hawk-alpha@idmc.ch")
        user = User.objects.get(email="hawk-alpha@idmc.ch")
        self.assertEqual(user.username, "hawk-alpha@idmc.ch")
        self.assertFalse(User.objects.filter(email=EMAIL).exists())

    def test_username_option_is_gone(self):
        with self.assertRaises(TypeError):
            _run(username="hawk")

    def test_account_is_found_by_email_ignoring_case(self):
        _run()
        User.objects.filter(email=EMAIL).update(email=EMAIL.upper())

        output = _run()

        self.assertEqual(User.objects.count(), 1)
        user = User.objects.get()
        self.assertEqual(user.email, EMAIL.upper())
        self.assertNotIn("Created", output)
        self.assertEqual(_user_permissions(user), set(HAWK_PERMISSIONS))

    def test_email_of_a_user_without_the_bulk_edit_permission_errors(self):
        other = User.objects.create_user(username=EMAIL, email=EMAIL.upper(), password="x")

        with self.assertRaisesMessage(CommandError, "hulk.trigger_hulkbulkedit"):
            _run()

        other.refresh_from_db()
        self.assertTrue(other.check_password("x"))
        self.assertEqual(_user_permissions(other), set())
        self.assertEqual(User.objects.count(), 1)

    def test_several_users_with_the_email_error(self):
        permission = Permission.objects.get(content_type__app_label="hulk", codename="trigger_hulkbulkedit")
        for email in [EMAIL, EMAIL.upper()]:
            User.objects.create_user(username=email, email=email, password="x").user_permissions.add(permission)

        with self.assertRaisesMessage(CommandError, "Several users"):
            _run()

    def test_rerun_is_a_no_op(self):
        _run()
        user = User.objects.get(email=EMAIL)

        output = _run()

        user_after = User.objects.get(email=EMAIL)
        self.assertNotIn("Created", output)
        self.assertIn("Password unchanged", output)
        self.assertIn("Permissions unchanged", output)
        self.assertEqual(user_after.password, user.password)
        self.assertEqual(_user_permissions(user_after), set(HAWK_PERMISSIONS))
        self.assertEqual(User.objects.filter(email=EMAIL).count(), 1)

    def test_rerun_with_new_password_changes_it(self):
        _run()

        output = _run(password="hawk-password-2")

        user = User.objects.get(email=EMAIL)
        self.assertIn("Password changed", output)
        self.assertTrue(user.check_password("hawk-password-2"))
        self.assertFalse(user.check_password(PASSWORD))

    def test_existing_account_is_reset_to_the_hawk_account(self):
        _run()
        user = User.objects.get(email=EMAIL)
        user.is_active = False
        user.is_staff = True
        user.is_superuser = True
        user.save()
        Portfolio.objects.create(user=user, role=USER_ROLE.ADMIN)
        user.groups.add(Group.objects.create(name="extra"))
        user.user_permissions.add(Permission.objects.get(codename="trigger_hulkbulkimport"))

        output = _run()

        user = User.objects.get(email=EMAIL)
        self.assertIn("Permissions changed", output)
        self.assertTrue(user.is_active)
        self.assertFalse(user.is_staff)
        self.assertFalse(user.is_superuser)
        self.assertEqual(list(user.portfolios.values_list("role", flat=True)), [USER_ROLE.GUEST])
        self.assertEqual(list(user.groups.values_list("name", flat=True)), [USER_ROLE.GUEST.name])
        self.assertEqual(user.get_all_permissions(), set(HAWK_PERMISSIONS))

    def test_unset_env_var_errors(self):
        with self.assertRaisesMessage(CommandError, PASSWORD_ENV):
            _run(password=None)
        self.assertFalse(User.objects.filter(email=EMAIL).exists())

    def test_empty_env_var_errors(self):
        with self.assertRaisesMessage(CommandError, PASSWORD_ENV):
            _run(password="")
        self.assertFalse(User.objects.filter(email=EMAIL).exists())

    def test_wrong_env_var_name_errors(self):
        out = StringIO()
        with patch.dict(os.environ, {PASSWORD_ENV: PASSWORD}):
            with self.assertRaisesMessage(CommandError, "HAWK_PASSWORD_TYPO"):
                call_command("create_hawk_user", password_env="HAWK_PASSWORD_TYPO", stdout=out)

    def test_password_env_is_required(self):
        with self.assertRaises(CommandError):
            call_command("create_hawk_user")


class TestHawkUserAccess(HelixGraphQLTestCase):
    """Hawk logs in with the password (pyhelix) and calls the mutations."""

    def setUp(self):
        _run()
        # Failed login attempts are counted in the cache, which outlives a test run.
        User._reset_login_cache(EMAIL)
        response = self.query(LOGIN_MUTATION, variables={"email": EMAIL, "password": PASSWORD})
        self.assertResponseNoErrors(response)
        self.assertTrue(response.json()["data"]["login"]["ok"], response.json())

    def assertPermissionDenied(self, response):
        errors = response.json().get("errors") or []
        self.assertTrue(any("permission" in error["message"] for error in errors), errors)

    def _upload(self, name="edit.jsonl"):
        return SimpleUploadedFile(name, b'{"id": 1}\n', content_type="application/x-jsonlines")

    def test_login_keeps_the_hawk_permissions(self):
        user = User.objects.get(email=EMAIL)
        self.assertEqual(user.get_all_permissions(), set(HAWK_PERMISSIONS))

    def test_can_trigger_bulk_edit(self):
        operations = {
            "query": BULK_EDIT_MUTATION,
            "variables": {"data": {"name": "hawk:fill_pcode", "triggerAction": "FILL_PCODE", "editFile": None}},
        }
        with patch("apps.hulk.tasks.process_hulk_bulk_import.apply_async"), self.captureOnCommitCallbacks(execute=True):
            response = self._client.post(
                "/graphql",
                data={
                    "operations": json.dumps(operations),
                    "map": json.dumps({"0": ["variables.data.editFile"]}),
                    "0": self._upload(),
                },
            )
        self.assertResponseNoErrors(response)
        result = response.json()["data"]["triggerHulkBulkEdit"]
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["result"]["status"], "PENDING")

    def test_cannot_trigger_bulk_import(self):
        operations = {
            "query": BULK_IMPORT_MUTATION,
            "variables": {"data": {"datasets": [{"importType": "EVENT", "importFile": None}]}},
        }
        response = self._client.post(
            "/graphql",
            data={
                "operations": json.dumps(operations),
                "map": json.dumps({"0": ["variables.data.datasets.0.importFile"]}),
                "0": self._upload("events.jsonl"),
            },
        )
        self.assertPermissionDenied(response)
        self.assertIsNone(response.json()["data"]["triggerHulkBulkImport"])

    def test_cannot_update_event(self):
        event = EventFactory.create(name="Before")
        response = self.query(UPDATE_EVENT_MUTATION, input_data={"id": event.id, "name": "After"})
        self.assertPermissionDenied(response)
        self.assertIsNone(response.json()["data"]["updateEvent"])
        event.refresh_from_db()
        self.assertEqual(event.name, "Before")
