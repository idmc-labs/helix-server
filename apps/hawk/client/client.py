"""
HTTP client for Hawk's push and jobs routes (hawk-server docs/helix-contract.md sections 3 and 4).

Request bodies are validated against the models generated from Hawk's openapi.json before they
are sent, so a body Hawk would refuse with 422 raises `pydantic.ValidationError` here instead.
"""

import enum
import typing
from dataclasses import dataclass

import httpx
import pydantic
from django.conf import settings

from apps.hawk.jobs import FILL_EVENT_NARRATIVE, FILL_PCODE

from . import models

MAX_DETAIL_LENGTH = 1000

PUSH_REQUEST_MODELS: typing.Dict[str, typing.Type[pydantic.BaseModel]] = {
    FILL_PCODE: models.FillPcodePushRequest,
    FILL_EVENT_NARRATIVE: models.FillEventNarrativePushRequest,
}

_JOB_VERSIONS = pydantic.TypeAdapter(typing.Dict[str, models.JobVersion])


class HawkClientError(Exception):
    pass


class PushOutcome(enum.Enum):
    # 202: Hawk stored and queued every entity.
    ACCEPTED = "accepted"
    # 429: the background queue is full; nothing was stored.
    QUEUE_FULL = "queue_full"
    # Any other status, or a 202 whose body is not a PushAccepted; nothing was stored.
    ERROR = "error"
    # No response in time; Hawk may have stored the push.
    TIMEOUT = "timeout"
    # Connection or protocol failure.
    TRANSPORT_ERROR = "transport_error"


@dataclass(frozen=True)
class PushResult:
    outcome: PushOutcome
    status_code: typing.Optional[int] = None
    # Set for ACCEPTED only.
    accepted: typing.Optional[models.PushAccepted] = None
    # Truncated response body, or the transport error.
    detail: str = ""
    # Set for a 422 whose body is Hawk's ValidationErrors.
    validation_errors: typing.Optional[models.ValidationErrors] = None

    @property
    def ok(self) -> bool:
        return self.outcome == PushOutcome.ACCEPTED


def _truncate(text: str) -> str:
    if len(text) <= MAX_DETAIL_LENGTH:
        return text
    return text[:MAX_DETAIL_LENGTH] + "..."


def max_push_entities(job: str) -> int:
    """The most entities one push of `job` may carry, read from the job's request model."""
    for constraint in PUSH_REQUEST_MODELS[job].model_fields["entities"].metadata:
        max_length = getattr(constraint, "max_length", None)
        if max_length is not None:
            return max_length
    raise KeyError(f"No entity limit for {job}")


def push_path(job: str) -> str:
    return f"api/v1/push/{job.replace('_', '-')}/"


class HawkClient:
    def __init__(
        self,
        base_url: str,
        token: str,
        timeout: float,
        transport: typing.Optional[httpx.BaseTransport] = None,
    ):
        self.base_url = base_url
        self.timeout = timeout
        self._client = httpx.Client(
            base_url=base_url,
            headers={"Authorization": f"Bearer {token}"},
            timeout=timeout,
            transport=transport,
        )

    def close(self):
        self._client.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        self.close()

    def build_push_body(
        self,
        job: str,
        entities: typing.Iterable[typing.Mapping[str, typing.Any]],
        queue: typing.Optional[str] = None,
    ) -> typing.Dict[str, typing.Any]:
        """
        The validated JSON body of a push. Each entity is `{"id", "preconditions", "input"}`.
        Raises KeyError for a job without push route, pydantic.ValidationError for an invalid body.
        """
        request_model = PUSH_REQUEST_MODELS[job]
        data: typing.Dict[str, typing.Any] = {"entities": list(entities)}
        if queue is not None:
            data["queue"] = queue
        return request_model.model_validate(data).model_dump(mode="json", exclude_unset=True)

    def push(
        self,
        job: str,
        entities: typing.Iterable[typing.Mapping[str, typing.Any]],
        queue: typing.Optional[str] = None,
    ) -> PushResult:
        """
        Pushes entities to the job's queue (the job's default queue when `queue` is None).
        HTTP and transport failures are returned as a PushResult, never raised.
        """
        body = self.build_push_body(job, entities, queue)
        try:
            response = self._client.post(push_path(job), json=body)
        except httpx.TimeoutException as e:
            return PushResult(PushOutcome.TIMEOUT, detail=_truncate(f"{type(e).__name__}: {e}"))
        except httpx.HTTPError as e:
            return PushResult(PushOutcome.TRANSPORT_ERROR, detail=_truncate(f"{type(e).__name__}: {e}"))

        detail = _truncate(response.text)
        if response.status_code == 202:
            try:
                accepted = models.PushAccepted.model_validate_json(response.content)
            except pydantic.ValidationError:
                return PushResult(PushOutcome.ERROR, status_code=202, detail=detail)
            return PushResult(PushOutcome.ACCEPTED, status_code=202, accepted=accepted)
        if response.status_code == 429:
            return PushResult(PushOutcome.QUEUE_FULL, status_code=429, detail=detail)
        if response.status_code == 422:
            try:
                validation_errors = models.ValidationErrors.model_validate_json(response.content)
            except pydantic.ValidationError:
                validation_errors = None
            return PushResult(PushOutcome.ERROR, status_code=422, detail=detail, validation_errors=validation_errors)
        return PushResult(PushOutcome.ERROR, status_code=response.status_code, detail=detail)

    def get_jobs(self) -> typing.Dict[str, int]:
        """Current output version of each job, keyed by trigger action. Raises HawkClientError on any failure."""
        try:
            response = self._client.get("api/v1/jobs/")
        except httpx.HTTPError as e:
            raise HawkClientError(f"GET /api/v1/jobs/ failed: {type(e).__name__}: {e}") from e
        if response.status_code != 200:
            raise HawkClientError(f"GET /api/v1/jobs/ returned {response.status_code}: {_truncate(response.text)}")
        try:
            jobs = _JOB_VERSIONS.validate_json(response.content)
        except pydantic.ValidationError as e:
            raise HawkClientError(f"GET /api/v1/jobs/ returned an unexpected body: {_truncate(response.text)}") from e
        return {job: job_version.version for job, job_version in jobs.items()}


def get_hawk_client(transport: typing.Optional[httpx.BaseTransport] = None) -> typing.Optional[HawkClient]:
    """A client from the HAWK_* settings, or None while HAWK_INTEGRATION_ENABLED is false."""
    if not settings.HAWK_INTEGRATION_ENABLED:
        return None
    return HawkClient(
        settings.HAWK_API_URL,
        settings.HAWK_API_TOKEN,
        timeout=settings.HAWK_HTTP_TIMEOUT_SECONDS,
        transport=transport,
    )
