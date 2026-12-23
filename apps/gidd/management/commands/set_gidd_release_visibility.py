from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.gidd.models import GiddRelease
from helix.caches import external_api_cache


class Command(BaseCommand):
    help = "Developers only: show or hide a GIDD release, then clear and warm the GIDD export cache."

    def add_arguments(self, parser):
        parser.add_argument("--release-id", type=int, required=True, help="ID of the GIDD release")
        visibility = parser.add_mutually_exclusive_group(required=True)
        visibility.add_argument("--visible", dest="is_visible", action="store_true", help="Show the release in GIDD")
        visibility.add_argument("--hidden", dest="is_visible", action="store_false", help="Hide the release from GIDD")
        parser.add_argument(
            "--client-id",
            type=str,
            required=True,
            help="Active client_id used to warm the cache. Use `gidd_helper clients` to list options.",
        )

    def handle(self, *args, **options):
        client_id = options["client_id"]
        # Checked first: the warmup would refuse it only after the flag is saved and the cache is empty.
        if client_id not in (external_api_cache.get("client_ids", []) or []):
            raise CommandError(
                f"client_id '{client_id}' is not active. Use `gidd_helper clients` to list active client_ids."
            )

        with transaction.atomic():
            release = GiddRelease.objects.select_for_update().filter(id=options["release_id"]).first()
            if release is None:
                raise CommandError("GIDD release does not exist.")
            release.is_visible_in_gidd = options["is_visible"]
            release.save(update_fields=["is_visible_in_gidd", "modified_at"])

        state = "visible" if release.is_visible_in_gidd else "hidden"
        self.stdout.write(f"Release {release} is now {state}.")

        # For any release and even when the flag did not change: every export lists the earlier
        # releases, and running the command again must be able to repair a failed clear or warmup.
        # After the commit, so no export is cached from the old value.
        call_command("gidd_helper", "clear", "--yes", stdout=self.stdout, stderr=self.stderr)
        call_command("gidd_helper", "warmup", "--client-id", client_id, stdout=self.stdout, stderr=self.stderr)
