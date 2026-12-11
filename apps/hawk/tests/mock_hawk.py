"""
A fake Hawk behind `httpx.MockTransport`, and flagged entities to push to it.
"""

import json
import typing
from collections import defaultdict

import httpx

from apps.hawk.client.client import HawkClient
from apps.hawk.jobs import FILL_EVENT_NARRATIVE, FILL_PCODE
from utils.factories import CountryFactory, EventFactory, FigureLocationFactory

BASE_URL = "https://hawk.example.com/"
TOKEN = "hawk-token"
RUN_ID = "0b1f6f3e-8f3c-4b8e-9a0c-3d1c2f9e7a10"

JOB_BY_PATH = {
    "/api/v1/push/fill-pcode/": FILL_PCODE,
    "/api/v1/push/fill-event-narrative/": FILL_EVENT_NARRATIVE,
}


def accepted(request: httpx.Request) -> httpx.Response:
    count = len(json.loads(request.content)["entities"])
    return httpx.Response(
        202,
        json={"run_id": RUN_ID, "run_url": f"https://hawk.example.com/runs/{RUN_ID}/", "accepted": count},
    )


def respond(status_code: int, body=None) -> typing.Callable[[httpx.Request], httpx.Response]:
    def _respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, json=body if body is not None else {"detail": f"status {status_code}"})

    return _respond


def validation_errors(*errors: typing.Tuple[typing.List[typing.Union[str, int]], str]) -> dict:
    """A 422 body (Hawk's `ValidationErrors`) with one item per `(loc, msg)`."""
    return {"detail": [{"type": "value_error", "loc": loc, "msg": msg} for loc, msg in errors]}


def raise_(exc: Exception) -> typing.Callable[[httpx.Request], httpx.Response]:
    def _raise(request: httpx.Request) -> httpx.Response:
        raise exc

    return _raise


class FakeHawk:
    """
    Answers each push with the job's next responder (the last one repeats); 202 by default.
    Records the request bodies per job.
    """

    def __init__(self, **responders: typing.Sequence[typing.Callable[[httpx.Request], httpx.Response]]):
        self.responders = {job: list(items) for job, items in responders.items()}
        self.bodies: typing.Dict[str, typing.List[dict]] = defaultdict(list)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        job = JOB_BY_PATH[request.url.path]
        self.bodies[job].append(json.loads(request.content))
        responders = self.responders.get(job) or [accepted]
        responder = responders.pop(0) if len(responders) > 1 else responders[0]
        return responder(request)

    def client(self) -> HawkClient:
        return HawkClient(BASE_URL, TOKEN, timeout=5, transport=httpx.MockTransport(self))

    def sent_ids(self, job: str) -> typing.List[typing.List[int]]:
        return [[entity["id"] for entity in body["entities"]] for body in self.bodies[job]]


class HawkEntitiesMixin:
    """Creates entities with valid input; the hawk receivers flag them on save."""

    def setUp(self):
        super().setUp()
        self.country = CountryFactory.create(iso2="NP", iso3="NPL")

    def create_location(self, **kwargs):
        data = dict(lat=27.7, lon=85.3, country_code="NP")
        data.update(kwargs)
        return FigureLocationFactory.create(**data)

    def create_event(self, **kwargs):
        data = dict(name="Nepal floods", countries=[self.country])
        data.update(kwargs)
        return EventFactory.create(**data)
