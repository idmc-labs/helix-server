"""Triggering a GIDD run notifies its triggerer once; the notification shows the run's live status."""

from unittest import mock

from apps.gidd.models import StatusLog
from apps.gidd.tests.test_generation_lock import run_generation
from apps.gidd.tests.test_gidd_release_mutations import UPDATE_GIDD_DATA_MUTATION, make_release
from apps.notification.models import Notification
from apps.users.enums import USER_ROLE
from utils.factories import MonitoringSubRegionFactory
from utils.tests import HelixGraphQLTestCase, create_user_with_role

NOTIFICATIONS_QUERY = """
    query {
      notifications {
        results { type actor { id } statusLog { id status release { id } } }
      }
    }
"""


class TestGiddUpdateNotification(HelixGraphQLTestCase):
    def setUp(self) -> None:
        super().setUp()
        sub_region = MonitoringSubRegionFactory.create().id
        self.admin = create_user_with_role(USER_ROLE.ADMIN.name, monitoring_sub_region=sub_region)
        self.other_admin = create_user_with_role(USER_ROLE.ADMIN.name, monitoring_sub_region=sub_region)
        self.release = make_release()
        self.force_login(self.admin)

    def _trigger(self):
        with mock.patch("apps.gidd.tasks.update_gidd_data"):
            response = self.query(UPDATE_GIDD_DATA_MUTATION, variables={"releaseId": self.release.id})
        self.assertResponseNoErrors(response)
        return StatusLog.objects.get()

    def _notifications(self):
        response = self.query(NOTIFICATIONS_QUERY)
        self.assertResponseNoErrors(response)
        return response.json()["data"]["notifications"]["results"]

    def test_triggerer_gets_one_pending_notification(self):
        log = self._trigger()

        notification = Notification.objects.get()
        self.assertEqual(notification.recipient, self.admin)
        self.assertEqual(notification.status_log, log)
        self.assertEqual(
            self._notifications(),
            [
                {
                    "type": "GIDD_DATA_UPDATE",
                    "actor": None,
                    "statusLog": {"id": str(log.id), "status": "PENDING", "release": {"id": str(self.release.id)}},
                }
            ],
        )
        self.assertFalse(Notification.objects.filter(recipient=self.other_admin).exists())

    def test_notification_shows_success(self):
        log = self._trigger()
        run_generation(log.id)

        [notification] = self._notifications()
        self.assertEqual(notification["statusLog"]["status"], "SUCCESS")

    def test_notification_shows_failure(self):
        log = self._trigger()

        def fail():
            raise RuntimeError("boom")

        run_generation(log.id, insert_row=fail)

        [notification] = self._notifications()
        self.assertEqual(notification["statusLog"]["status"], "FAILED")
        # The run's rollback never takes the notification with it: it was committed at trigger time.
        self.assertEqual(Notification.objects.count(), 1)

    def test_refused_trigger_sends_no_notification(self):
        self._trigger()
        with mock.patch("apps.gidd.tasks.update_gidd_data"):
            # A second trigger is refused while the first run is pending.
            self.query(UPDATE_GIDD_DATA_MUTATION, variables={"releaseId": self.release.id})

        self.assertEqual(Notification.objects.count(), 1)
