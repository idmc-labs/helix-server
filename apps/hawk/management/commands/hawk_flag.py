import typing

from django.core.management.base import BaseCommand, CommandError
from django.db.models import Q

from apps.hawk.client.client import HawkClientError, get_hawk_client
from apps.hawk.jobs import FILL_EVENT_NARRATIVE, FILL_PCODE, FLAG_VALUES, HAWK_JOBS, recompute_hawk_hash

JOBS = (FILL_PCODE, FILL_EVENT_NARRATIVE)
CHUNK_SIZE = 1000


def _parse_ids(value: str) -> typing.List[int]:
    try:
        return [int(item) for item in value.split(",") if item.strip()]
    except ValueError:
        raise CommandError(f"--ids must be comma-separated integers, got {value!r}") from None


def _current_version(job: str) -> int:
    client = get_hawk_client()
    if client is None:
        raise CommandError(
            "--below-current reads job versions from Hawk, but the Hawk integration is disabled "
            "(HAWK_INTEGRATION_ENABLED is false)"
        )
    with client:
        try:
            versions = client.get_jobs()
        except HawkClientError as e:
            raise CommandError(f"Cannot read Hawk job versions: {e}") from e
    if job not in versions:
        raise CommandError(f"Hawk reports no version for {job}")
    return versions[job]


class Command(BaseCommand):
    """
    Flags entities of a Hawk job for processing, so the sweep pushes them.

    Only rows with a valid input (non-null `hawk_hash`) that are not flagged yet are considered.
    Selected rows with a null `hawk_hash` are recomputed first, so those with a valid input get
    their hash and are flagged too. Without a version option every such row is flagged (the
    initial backlog). Flagging restarts `hawk_request_count` and clears `hawk_last_sent`. Writes
    go through QuerySet.update and bulk_update, so `modified_at` stays as it is.
    """

    help = "Flag entities of a Hawk job for processing."

    def add_arguments(self, parser):
        parser.add_argument("--job", required=True, choices=JOBS)
        version = parser.add_mutually_exclusive_group()
        version.add_argument(
            "--below-version",
            type=int,
            metavar="N",
            help="Only rows Hawk never wrote or wrote with a job version below N.",
        )
        version.add_argument(
            "--below-current",
            action="store_true",
            help="Like --below-version, with N read from Hawk's GET /api/v1/jobs/.",
        )
        parser.add_argument("--ids", type=_parse_ids, help="Only these comma-separated ids.")
        parser.add_argument("--dry-run", action="store_true", help="Print the count without flagging.")

    def handle(self, *args, job, below_version, below_current, ids, dry_run, **options):
        hawk_job = HAWK_JOBS[job]
        candidates = hawk_job.model._default_manager.all()
        description = job
        if below_current:
            below_version = _current_version(job)
        if below_version is not None:
            candidates = candidates.filter(Q(hawk_version__isnull=True) | Q(hawk_version__lt=below_version))
            description = f"{job} below version {below_version}"
        if ids is not None:
            candidates = candidates.filter(pk__in=ids)
        missing_hash = candidates.filter(hawk_hash__isnull=True)
        queryset = candidates.filter(hawk_hash__isnull=False, hawk_processing_needed=False)

        if dry_run:
            hashable = sum(1 for _, _, data in hawk_job.iter_inputs(missing_hash, CHUNK_SIZE) if data is not None)
            self.stdout.write(f"Would flag {queryset.count() + hashable} {job} entities ({description}).")
            return

        # A new valid hash flags the row.
        flagged = recompute_hawk_hash(missing_hash, CHUNK_SIZE)
        last_pk = None
        queryset = queryset.order_by("pk")
        while True:
            chunk_qs = queryset if last_pk is None else queryset.filter(pk__gt=last_pk)
            chunk = list(chunk_qs.values_list("pk", flat=True)[:CHUNK_SIZE])
            if not chunk:
                break
            flagged += queryset.filter(pk__in=chunk).update(**FLAG_VALUES)
            last_pk = chunk[-1]
        self.stdout.write(f"Flagged {flagged} {job} entities ({description}).")
