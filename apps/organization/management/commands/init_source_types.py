from collections import Counter

from django.core.management.base import BaseCommand
from django.db import transaction

from apps.organization.constants import SOURCE_TYPES
from apps.organization.models import SourceSubType, SourceType


class Command(BaseCommand):
    help = "Initialize or update source types and subtypes."

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Validate and save, then roll back without committing.",
        )

    @transaction.atomic
    def handle(self, *args, **options):
        types: Counter = Counter()
        sub_types: Counter = Counter()

        for type_name, (level, sub_type_names) in SOURCE_TYPES.items():
            source_type = self.sync(
                types, SourceType, lookup={"name__iexact": type_name}, defaults={"name": type_name, "level": level}
            )
            for name in sub_type_names:
                self.sync(
                    sub_types,
                    SourceSubType,
                    lookup={"name__iexact": name, "source_type": source_type},
                    defaults={"name": name},
                )

        for label, tally in (("Source types", types), ("Source subtypes", sub_types)):
            self.stdout.write(
                f"{label}: created {tally['created']}, updated {tally['updated']}, unchanged {tally['unchanged']}"
            )

        if options["dry_run"]:
            transaction.set_rollback(True)
            self.stdout.write(self.style.WARNING("DRY RUN: rolled back."))

    def sync(self, tally: Counter, model, lookup: dict, defaults: dict):
        instance, created = model.objects.get_or_create(**lookup, defaults=defaults)
        changed_fields = [field for field, value in defaults.items() if getattr(instance, field) != value]
        if created:
            tally["created"] += 1
        elif changed_fields:
            for field in changed_fields:
                setattr(instance, field, defaults[field])
            instance.save(update_fields=changed_fields)
            tally["updated"] += 1
        else:
            tally["unchanged"] += 1
        return instance
