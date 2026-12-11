"""
Tests for the Hawk push client against `httpx.MockTransport` (hawk-server docs/helix-contract.md sections 3 and 4).
"""

import json
import uuid

import httpx
import pydantic
from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase, override_settings

from apps.hawk.client import client as client_module
from apps.hawk.client.client import (
    HawkClient,
    HawkClientError,
    PushOutcome,
    get_hawk_client,
)
from apps.hawk.jobs import FILL_EVENT_NARRATIVE, FILL_PCODE
from helix.settings import check_hawk_settings

BASE_URL = "https://hawk.example.com/"
TOKEN = "hawk-token"
RUN_ID = "0b1f6f3e-8f3c-4b8e-9a0c-3d1c2f9e7a10"

LOCATION_ENTITY = {
    "id": 123,
    "preconditions": {"hawk_hash": "9f2c"},
    "input": {"lat": 27.7, "lon": 85.3, "country_code": "NPL"},
}

EVENT_ENTITY = {
    "id": 7,
    "preconditions": {"hawk_hash": "ab12"},
    "input": {
        "name": "Nepal floods",
        "start_date": "2024-07-01",
        "end_date": "2024-07-10",
        "countries": ["NPL"],
        "cause": "disaster",
        "event_narrative": None,
    },
}


def _accepted(accepted=1):
    return httpx.Response(
        202,
        json={"run_id": RUN_ID, "run_url": f"https://hawk.example.com/runs/{RUN_ID}/", "accepted": accepted},
    )


class Recorder:
    """A MockTransport handler that records requests and answers with `response` (or raises it)."""

    def __init__(self, response):
        self.response = response
        self.requests = []

    def __call__(self, request: httpx.Request):
        self.requests.append(request)
        if isinstance(self.response, Exception):
            raise self.response
        return self.response

    @property
    def body(self):
        return json.loads(self.requests[-1].content)


def _client(response, base_url=BASE_URL):
    recorder = Recorder(response)
    return HawkClient(base_url, TOKEN, timeout=5, transport=httpx.MockTransport(recorder)), recorder


class TestHawkClientPush(SimpleTestCase):
    def test_push_posts_to_the_job_route_with_bearer_token(self):
        client, recorder = _client(_accepted())

        client.push(FILL_PCODE, [LOCATION_ENTITY])

        request = recorder.requests[0]
        self.assertEqual(request.method, "POST")
        self.assertEqual(str(request.url), "https://hawk.example.com/api/v1/push/fill-pcode/")
        self.assertEqual(request.headers["Authorization"], f"Bearer {TOKEN}")
        self.assertEqual(request.headers["Content-Type"], "application/json")

    def test_event_narrative_route(self):
        client, recorder = _client(_accepted())

        client.push(FILL_EVENT_NARRATIVE, [EVENT_ENTITY])

        self.assertEqual(str(recorder.requests[0].url), "https://hawk.example.com/api/v1/push/fill-event-narrative/")
        self.assertEqual(recorder.body, {"entities": [EVENT_ENTITY]})

    def test_base_url_path_prefix_is_kept(self):
        client, recorder = _client(_accepted(), base_url="https://example.com/hawk")

        client.push(FILL_PCODE, [LOCATION_ENTITY])

        self.assertEqual(str(recorder.requests[0].url), "https://example.com/hawk/api/v1/push/fill-pcode/")

    def test_body_shape(self):
        client, recorder = _client(_accepted(2))
        second = {**LOCATION_ENTITY, "id": 124, "preconditions": {"hawk_hash": "77aa"}}

        client.push(FILL_PCODE, [LOCATION_ENTITY, second])

        self.assertEqual(recorder.body, {"entities": [LOCATION_ENTITY, second]})

    def test_queue_is_sent_when_given(self):
        client, recorder = _client(_accepted())

        client.push(FILL_PCODE, [LOCATION_ENTITY], queue="background")

        self.assertEqual(recorder.body, {"queue": "background", "entities": [LOCATION_ENTITY]})

    def test_202_is_accepted(self):
        client, _ = _client(_accepted(1))

        result = client.push(FILL_PCODE, [LOCATION_ENTITY])

        self.assertEqual(result.outcome, PushOutcome.ACCEPTED)
        self.assertTrue(result.ok)
        self.assertEqual(result.status_code, 202)
        self.assertEqual(result.accepted.run_id, uuid.UUID(RUN_ID))
        self.assertEqual(result.accepted.run_url, f"https://hawk.example.com/runs/{RUN_ID}/")
        self.assertEqual(result.accepted.accepted, 1)

    def test_202_with_unexpected_body_is_an_error(self):
        client, _ = _client(httpx.Response(202, json={"run_id": "nope"}))

        result = client.push(FILL_PCODE, [LOCATION_ENTITY])

        self.assertEqual(result.outcome, PushOutcome.ERROR)
        self.assertFalse(result.ok)
        self.assertEqual(result.status_code, 202)
        self.assertIn("nope", result.detail)

    def test_429_is_queue_full(self):
        detail = "Background queue is full: 4900 queued, 1000 pushed, limit 5000."
        client, _ = _client(httpx.Response(429, json={"detail": detail}))

        result = client.push(FILL_PCODE, [LOCATION_ENTITY])

        self.assertEqual(result.outcome, PushOutcome.QUEUE_FULL)
        self.assertFalse(result.ok)
        self.assertEqual(result.status_code, 429)
        self.assertIsNone(result.accepted)
        self.assertIn(detail, result.detail)

    def test_422_is_an_error_with_the_body(self):
        body = {"detail": [{"type": "less_than_equal", "loc": ["body", "entities", 0, "input", "lat"], "msg": "bad"}]}
        client, _ = _client(httpx.Response(422, json=body))

        result = client.push(FILL_PCODE, [LOCATION_ENTITY])

        self.assertEqual(result.outcome, PushOutcome.ERROR)
        self.assertEqual(result.status_code, 422)
        self.assertIn("less_than_equal", result.detail)
        [error] = result.validation_errors.detail
        self.assertEqual(error.loc, ["body", "entities", 0, "input", "lat"])
        self.assertEqual(error.msg, "bad")

    def test_422_parses_a_body_longer_than_the_detail(self):
        errors = [
            {"type": "less_than_equal", "loc": ["body", "entities", index, "input", "lat"], "msg": "x" * 100}
            for index in range(50)
        ]
        client, _ = _client(httpx.Response(422, json={"detail": errors}))

        result = client.push(FILL_PCODE, [LOCATION_ENTITY])

        self.assertEqual(len(result.validation_errors.detail), 50)

    def test_422_without_validation_errors_body(self):
        client, _ = _client(httpx.Response(422, json={"detail": "nope"}))

        result = client.push(FILL_PCODE, [LOCATION_ENTITY])

        self.assertEqual(result.outcome, PushOutcome.ERROR)
        self.assertIsNone(result.validation_errors)

    def test_500_is_an_error_with_a_truncated_body(self):
        client, _ = _client(httpx.Response(500, text="x" * 10000))

        result = client.push(FILL_PCODE, [LOCATION_ENTITY])

        self.assertEqual(result.outcome, PushOutcome.ERROR)
        self.assertEqual(result.status_code, 500)
        self.assertLessEqual(len(result.detail), client_module.MAX_DETAIL_LENGTH + 3)
        self.assertTrue(result.detail.endswith("..."))

    def test_401_is_an_error(self):
        client, _ = _client(httpx.Response(401, json={"detail": "Unauthorized"}))

        result = client.push(FILL_PCODE, [LOCATION_ENTITY])

        self.assertEqual(result.outcome, PushOutcome.ERROR)
        self.assertEqual(result.status_code, 401)

    def test_timeout(self):
        client, _ = _client(httpx.ReadTimeout("timed out"))

        result = client.push(FILL_PCODE, [LOCATION_ENTITY])

        self.assertEqual(result.outcome, PushOutcome.TIMEOUT)
        self.assertFalse(result.ok)
        self.assertIsNone(result.status_code)
        self.assertIn("timed out", result.detail)

    def test_transport_error(self):
        client, _ = _client(httpx.ConnectError("connection refused"))

        result = client.push(FILL_PCODE, [LOCATION_ENTITY])

        self.assertEqual(result.outcome, PushOutcome.TRANSPORT_ERROR)
        self.assertIsNone(result.status_code)
        self.assertIn("connection refused", result.detail)

    def test_invalid_entity_raises_before_sending(self):
        client, recorder = _client(_accepted())
        bad = {**LOCATION_ENTITY, "input": {**LOCATION_ENTITY["input"], "lat": 100}}

        with self.assertRaises(pydantic.ValidationError) as ctx:
            client.push(FILL_PCODE, [bad])

        self.assertIn("lat", str(ctx.exception))
        self.assertEqual(recorder.requests, [])

    def test_missing_preconditions_raises_before_sending(self):
        client, recorder = _client(_accepted())
        bad = {key: value for key, value in LOCATION_ENTITY.items() if key != "preconditions"}

        with self.assertRaises(pydantic.ValidationError):
            client.push(FILL_PCODE, [bad])
        self.assertEqual(recorder.requests, [])

    def test_queue_not_allowed_for_the_job_raises_before_sending(self):
        client, recorder = _client(_accepted())

        with self.assertRaises(pydantic.ValidationError):
            client.push(FILL_PCODE, [LOCATION_ENTITY], queue="priority")
        self.assertEqual(recorder.requests, [])

    def test_too_many_entities_raises_before_sending(self):
        client, recorder = _client(_accepted())
        entities = [{**EVENT_ENTITY, "id": pk} for pk in range(1, 102)]

        with self.assertRaises(pydantic.ValidationError):
            client.push(FILL_EVENT_NARRATIVE, entities)
        self.assertEqual(recorder.requests, [])

    def test_unknown_job_raises(self):
        client, recorder = _client(_accepted())

        with self.assertRaises(KeyError):
            client.push("fill_nothing", [LOCATION_ENTITY])
        self.assertEqual(recorder.requests, [])


class TestHawkClientGetJobs(SimpleTestCase):
    def test_get_jobs(self):
        client, recorder = _client(
            httpx.Response(
                200,
                json={
                    "fill_pcode": {"version": 1},
                    "fill_event_narrative": {"version": 3},
                    "fill_public_figure_analysis": {"version": 1},
                },
            )
        )

        jobs = client.get_jobs()

        request = recorder.requests[0]
        self.assertEqual(request.method, "GET")
        self.assertEqual(str(request.url), "https://hawk.example.com/api/v1/jobs/")
        self.assertEqual(request.headers["Authorization"], f"Bearer {TOKEN}")
        self.assertEqual(jobs, {"fill_pcode": 1, "fill_event_narrative": 3, "fill_public_figure_analysis": 1})

    def test_get_jobs_error_status_raises(self):
        client, _ = _client(httpx.Response(401, json={"detail": "Unauthorized"}))

        with self.assertRaisesMessage(HawkClientError, "401"):
            client.get_jobs()

    def test_get_jobs_unexpected_body_raises(self):
        client, _ = _client(httpx.Response(200, json={"fill_pcode": {"version": "one"}}))

        with self.assertRaises(HawkClientError):
            client.get_jobs()

    def test_get_jobs_transport_error_raises(self):
        client, _ = _client(httpx.ConnectError("connection refused"))

        with self.assertRaisesMessage(HawkClientError, "connection refused"):
            client.get_jobs()


class TestGetHawkClient(SimpleTestCase):
    @override_settings(HAWK_INTEGRATION_ENABLED=False, HAWK_API_URL=BASE_URL, HAWK_API_TOKEN=TOKEN)
    def test_none_while_integration_is_disabled(self):
        self.assertIsNone(get_hawk_client())

    @override_settings(
        HAWK_INTEGRATION_ENABLED=True,
        HAWK_API_URL=BASE_URL,
        HAWK_API_TOKEN=TOKEN,
        HAWK_HTTP_TIMEOUT_SECONDS=12,
    )
    def test_client_from_settings(self):
        client = get_hawk_client()

        self.assertIsInstance(client, HawkClient)
        self.assertEqual(client.base_url, BASE_URL)
        self.assertEqual(client.timeout, 12)

    def test_settings_defaults(self):
        from django.conf import settings

        self.assertIs(settings.HAWK_INTEGRATION_ENABLED, False)
        self.assertEqual(settings.HAWK_HTTP_TIMEOUT_SECONDS, 30)
        self.assertEqual(settings.HAWK_SWEEP_BATCH_SIZE_FILL_PCODE, 1000)
        self.assertEqual(settings.HAWK_SWEEP_BATCH_SIZE_FILL_EVENT_NARRATIVE, 100)
        self.assertEqual(settings.HAWK_SWEEP_MAX_BATCHES, 10)
        self.assertEqual(settings.HAWK_RESEND_THRESHOLD_MINUTES, 360)
        self.assertEqual(settings.HAWK_ALERT_REQUEST_COUNT_LIMIT, 5)
        self.assertEqual(settings.HAWK_SENTRY_COOLDOWN_MINUTES, 60)


class TestCheckHawkSettings(SimpleTestCase):
    def test_enabled_without_url_or_token_raises(self):
        cases = [
            ("", TOKEN, "HAWK_API_URL"),
            (BASE_URL, "", "HAWK_API_TOKEN"),
            ("", "", "HAWK_API_URL, HAWK_API_TOKEN"),
        ]
        for api_url, api_token, missing in cases:
            with self.subTest(missing=missing):
                with self.assertRaisesMessage(ImproperlyConfigured, missing):
                    check_hawk_settings(True, api_url, api_token)

    def test_enabled_with_url_and_token(self):
        check_hawk_settings(True, BASE_URL, TOKEN)

    def test_disabled_is_not_validated(self):
        check_hawk_settings(False, "", "")
