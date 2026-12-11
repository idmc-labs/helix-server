import datetime
import logging
import traceback
import typing
from dataclasses import asdict, dataclass

from django.conf import settings
from django.db import models
from django.db.models import F, Q
from django.utils import timezone

from apps.hawk.client.client import HawkClient, PushOutcome, PushResult, get_hawk_client
from apps.hawk.jobs import HAWK_JOBS
from apps.hawk.push import batch_size, push_entities
from apps.hawk.reporting import hawk_report
from helix.celery import app as celery_app
from utils.common import redis_lock

logger = logging.getLogger(__name__)

SWEEP_LOCK_KEY = "hawk_sweep"
SWEEP_SOFT_TIME_LIMIT = 25 * 60
SWEEP_TIME_LIMIT = 30 * 60
# Outlives the task's hard time limit, so a running sweep always holds the lock.
SWEEP_LOCK_TIMEOUT = SWEEP_TIME_LIMIT + 5 * 60
# Entities listed in a request limit alert.
ALERT_ENTITY_COUNT = 100
MAX_EXCEPTION_MESSAGE_LENGTH = 500


@dataclass
class SweepJobResult:
    # Pushes attempted, entities in accepted pushes.
    batches: int = 0
    sent: int = 0
    # done, max_batches, queue_full, error or exception.
    stopped: str = "done"


def eligible_queryset(job: str) -> models.QuerySet:
    """
    Flagged entities of `job` with a valid input that were never sent, or sent longer than
    HAWK_RESEND_THRESHOLD_MINUTES ago; never sent first, then oldest sent, then by id.
    """
    resend_before = timezone.now() - datetime.timedelta(minutes=settings.HAWK_RESEND_THRESHOLD_MINUTES)
    return (
        HAWK_JOBS[job]
        .model._default_manager.filter(
            Q(hawk_last_sent__isnull=True) | Q(hawk_last_sent__lt=resend_before),
            hawk_processing_needed=True,
            hawk_hash__isnull=False,
        )
        .order_by(F("hawk_last_sent").asc(nulls_first=True), "pk")
    )


def _failure_kind(result: PushResult) -> str:
    if result.outcome == PushOutcome.ERROR and result.status_code is not None:
        return str(result.status_code)
    return result.outcome.value


def _truncate(text: str) -> str:
    if len(text) <= MAX_EXCEPTION_MESSAGE_LENGTH:
        return text
    return text[:MAX_EXCEPTION_MESSAGE_LENGTH] + "..."


def validation_offenders(failure: PushResult, failed_ids: typing.Sequence[int]) -> typing.Dict[int, typing.List[str]]:
    """
    Entities of a refused push named by Hawk's 422 body, with their truncated error messages: an
    error whose `loc` is `["body", "entities", <index>, ...]` names `failed_ids[index]`.
    """
    offenders: typing.Dict[int, typing.List[str]] = {}
    if failure.status_code != 422 or failure.validation_errors is None:
        return offenders
    for error in failure.validation_errors.detail:
        loc = error.loc
        if len(loc) < 3 or loc[0] != "body" or loc[1] != "entities":
            continue
        index = loc[2]
        if not isinstance(index, int) or not 0 <= index < len(failed_ids):
            continue
        path = ".".join(str(part) for part in loc[3:])
        message = f"{path}: {error.msg}" if path else error.msg
        offenders.setdefault(failed_ids[index], []).append(_truncate(message))
    return offenders


def set_aside_offenders(job: str, offenders: typing.Dict[int, typing.List[str]]) -> None:
    """
    Records a push for entities Hawk refused with 422, so they wait for the resend threshold and
    reach the request limit alert if Hawk keeps refusing them, and reports them.
    """
    HAWK_JOBS[job].model._default_manager.filter(pk__in=list(offenders)).update(
        hawk_last_sent=timezone.now(),
        hawk_request_count=F("hawk_request_count") + 1,
    )
    entities = [[pk, messages] for pk, messages in sorted(offenders.items())]
    hawk_report(
        f"push:{job}:422",
        f"Hawk {job} push refused {len(entities)} entities: 422",
        extra={"job": job, "entities": entities[:ALERT_ENTITY_COUNT], "total": len(entities)},
    )


def sweep_job(client: HawkClient, job: str, result: SweepJobResult) -> None:
    """
    Pushes eligible entities of `job` one batch at a time until none are left, Hawk refuses a
    push, or HAWK_SWEEP_MAX_BATCHES pushes were made. Eligibility is queried again for every
    batch: entities just sent have a fresh `hawk_last_sent` and drop out.

    A 422 that names entities of the batch sets those aside (`set_aside_offenders`) and pushes
    the rest of the batch again; a 422 that names none stops the job like any other error.
    """
    size = batch_size(job)
    retry_ids: typing.List[int] = []
    while result.batches < settings.HAWK_SWEEP_MAX_BATCHES:
        ids = retry_ids or list(eligible_queryset(job).values_list("pk", flat=True)[:size])
        retry_ids = []
        if not ids:
            return
        summary = push_entities(job, ids, client=client)
        result.batches += 1
        result.sent += summary.sent
        failure = summary.failure
        if failure is None:
            continue
        if failure.outcome == PushOutcome.QUEUE_FULL:
            logger.info("Hawk %s: background queue is full, sweep stops for this job: %s", job, failure.detail)
            result.stopped = "queue_full"
            return
        offenders = validation_offenders(failure, summary.failed_ids)
        if offenders:
            set_aside_offenders(job, offenders)
            retry_ids = [pk for pk in summary.failed_ids if pk not in offenders]
            continue
        kind = _failure_kind(failure)
        hawk_report(
            f"push:{job}:{kind}",
            f"Hawk {job} push failed: {kind}",
            extra={
                "job": job,
                "outcome": failure.outcome.value,
                "status_code": failure.status_code,
                "detail": failure.detail,
            },
        )
        result.stopped = "error"
        return
    result.stopped = "max_batches"


def report_request_limit(job: str) -> None:
    """Reports flagged entities of `job` pushed more than HAWK_ALERT_REQUEST_COUNT_LIMIT times."""
    over_limit_qs = HAWK_JOBS[job].model._default_manager.filter(
        hawk_processing_needed=True,
        hawk_request_count__gt=settings.HAWK_ALERT_REQUEST_COUNT_LIMIT,
    )
    total = over_limit_qs.count()
    if not total:
        return
    rows = over_limit_qs.order_by("-hawk_request_count", "pk").values_list("pk", "hawk_request_count", "hawk_last_sent")
    entities = [
        [pk, count, last_sent.isoformat() if last_sent else None] for pk, count, last_sent in rows[:ALERT_ENTITY_COUNT]
    ]
    hawk_report(
        f"request_limit:{job}",
        f"Hawk {job}: {total} entities over request limit",
        level="warning",
        extra={"entities": entities, "total": total},
    )


def _report_exception(job: str, e: Exception) -> None:
    message = _truncate(str(e))
    hawk_report(
        f"sweep_exception:{job}:{type(e).__name__}",
        f"Hawk {job} sweep failed: {type(e).__name__}: {message}",
        extra={"job": job, "traceback": traceback.format_exc()},
    )


@redis_lock(SWEEP_LOCK_KEY, SWEEP_LOCK_TIMEOUT)
def _locked_sweep(client: HawkClient) -> typing.Dict[str, typing.Dict[str, typing.Any]]:
    results = {}
    for job in HAWK_JOBS:
        result = SweepJobResult()
        try:
            sweep_job(client, job, result)
        except Exception as e:
            result.stopped = "exception"
            _report_exception(job, e)
        results[job] = asdict(result)
    for job in HAWK_JOBS:
        try:
            report_request_limit(job)
        except Exception as e:
            _report_exception(job, e)
    return results


def run_sweep() -> typing.Union[typing.Dict[str, typing.Dict[str, typing.Any]], bool]:
    """
    Sweeps every job, then alerts on entities over the request limit. Returns the result per
    job, {} when Hawk is not configured, or False when another sweep holds the lock.
    """
    client = get_hawk_client()
    if client is None:
        return {}
    with client:
        return _locked_sweep(client)


@celery_app.task(soft_time_limit=SWEEP_SOFT_TIME_LIMIT, time_limit=SWEEP_TIME_LIMIT)
def sweep_hawk():
    return run_sweep()
