"""
Pushes Helix entities to Hawk (hawk-server docs/helix-contract.md section 3) and records the
accepted pushes on the entities.
"""

import typing
from dataclasses import dataclass, field

from django.conf import settings
from django.db.models import F
from django.utils import timezone

from apps.hawk.client.client import HawkClient, HawkClientError, PushResult, get_hawk_client, max_push_entities
from apps.hawk.jobs import HAWK_JOBS, HawkJob, compute_hawk_hash, recompute_hawk_hash

PushEntity = typing.Dict[str, typing.Any]


@dataclass
class PushSummary:
    job: str
    # Accepted pushes and the entities they carried.
    pushes: int = 0
    sent: int = 0
    # Requested ids not pushed: not found, or without a valid input.
    skipped: int = 0
    # The first push Hawk did not accept; later batches are not pushed.
    failure: typing.Optional[PushResult] = None
    # Ids of the entities in that push, in request order (Hawk's entity index -> id).
    failed_ids: typing.List[int] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.failure is None


def batch_size(job: str) -> int:
    """Entities per push: the job's HAWK_SWEEP_BATCH_SIZE_* setting, clamped to 1..Hawk's push limit."""
    configured = getattr(settings, f"HAWK_SWEEP_BATCH_SIZE_{job.upper()}")
    return max(1, min(configured, max_push_entities(job)))


def build_push_entities(job: HawkJob, ids: typing.Collection[int]) -> typing.List[PushEntity]:
    """
    The push entities for `ids` in pk order, leaving out ids without a row or a valid input.

    A stored `hawk_hash` that no longer matches the input (a write that skipped the hash
    bookkeeping) is recomputed first, so the precondition Hawk sends back matches the row.
    """
    manager = job.model._default_manager
    rows = []
    stale_ids = []
    for pk, stored_hash, data in job.iter_inputs(manager.filter(pk__in=ids)):
        current_hash = None if data is None else compute_hawk_hash(data)
        if current_hash != stored_hash:
            stale_ids.append(pk)
        if data is not None:
            rows.append((pk, current_hash, data))
    if stale_ids:
        recompute_hawk_hash(manager.filter(pk__in=stale_ids))
    return [{"id": pk, "preconditions": {"hawk_hash": hawk_hash}, "input": data} for pk, hawk_hash, data in rows]


def push_entities(
    job: str,
    ids: typing.Iterable[int],
    queue: typing.Optional[str] = None,
    client: typing.Optional[HawkClient] = None,
) -> PushSummary:
    """
    Pushes the entities `ids` of `job` to Hawk in batches of `batch_size(job)`.

    Each accepted batch sets `hawk_last_sent` and increments `hawk_request_count` of exactly its
    entities, without touching `modified_at`. Stops at the first push Hawk does not accept and
    returns it as `failure`. Raises HawkClientError when the Hawk integration is disabled and no
    client is given, and pydantic.ValidationError for a body Hawk's schema refuses (e.g. a queue the job
    does not allow).
    """
    if client is None:
        client = get_hawk_client()
        if client is None:
            raise HawkClientError("Hawk integration is disabled (HAWK_INTEGRATION_ENABLED is false)")
        with client:
            return push_entities(job, ids, queue=queue, client=client)

    hawk_job = HAWK_JOBS[job]
    ids = set(ids)
    entities = build_push_entities(hawk_job, ids)
    summary = PushSummary(job=job, skipped=len(ids) - len(entities))
    size = batch_size(job)
    for start in range(0, len(entities), size):
        batch = entities[start : start + size]
        result = client.push(job, batch, queue=queue)
        if not result.ok:
            summary.failure = result
            summary.failed_ids = [entity["id"] for entity in batch]
            return summary
        hawk_job.model._default_manager.filter(pk__in=[entity["id"] for entity in batch]).update(
            hawk_last_sent=timezone.now(),
            hawk_request_count=F("hawk_request_count") + 1,
        )
        summary.pushes += 1
        summary.sent += len(batch)
    return summary
