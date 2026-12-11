import typing

from django.db import models
from django.utils.translation import gettext_lazy as _


class HawkProcessingModel(models.Model):
    """
    Bookkeeping for entities that Hawk processes (see apps.hawk.jobs).

    The fields are not editable, so model forms and DRF model serializers leave them out of their inputs.
    """

    hawk_processing_needed = models.BooleanField(
        verbose_name=_("Hawk processing needed"),
        default=False,
        editable=False,
        help_text=_("Set when the Hawk input changes; cleared when Hawk writes its result."),
    )
    hawk_hash = models.CharField(
        verbose_name=_("Hawk hash"),
        max_length=64,
        null=True,
        editable=False,
        help_text=_("sha256 of the Hawk input. Empty when the input is incomplete or invalid."),
    )
    hawk_request_count = models.PositiveIntegerField(
        verbose_name=_("Hawk request count"),
        default=0,
        editable=False,
        help_text=_("Number of pushes to Hawk since the entity was last flagged."),
    )
    hawk_last_sent = models.DateTimeField(
        verbose_name=_("Hawk last sent"),
        null=True,
        editable=False,
        help_text=_("Time of the last push to Hawk."),
    )
    hawk_version = models.PositiveIntegerField(
        verbose_name=_("Hawk version"),
        null=True,
        editable=False,
        help_text=_("Hawk job version of the last write. Empty when Hawk never wrote this entity."),
    )

    class Meta:
        abstract = True

    @classmethod
    def hawk_owned_fields(cls) -> typing.FrozenSet[str]:
        """The bookkeeping fields plus the job output fields that only Hawk writes."""
        from apps.hawk.jobs import get_job_for_model

        return frozenset(HAWK_PROCESSING_FIELDS) | frozenset(get_job_for_model(cls).hawk_only_output_fields)

    def save(self, *args, **kwargs):
        """
        A full save of an existing row writes every concrete field except the Hawk-owned ones, so
        it never overwrites a Hawk write made after the instance was loaded. Those fields are
        written on create and by saves that name them in `update_fields`.
        """
        if (
            not args
            and kwargs.get("update_fields") is None
            and not kwargs.get("force_insert")
            and not self._state.adding
            and self.pk is not None
        ):
            owned = self.hawk_owned_fields()
            deferred = self.get_deferred_fields()
            kwargs["update_fields"] = [
                field.name
                for field in self._meta.concrete_fields
                if not field.primary_key and field.name not in owned and field.attname not in deferred
            ]
        super().save(*args, **kwargs)


def hawk_sweep_index(name: str) -> models.Index:
    """
    Partial index for the sweep's eligibility query (apps.hawk.tasks.eligible_queryset): flagged
    rows with a valid input, in the sweep's order (never sent first, then oldest sent, then id).
    """
    return models.Index(
        models.F("hawk_last_sent").asc(nulls_first=True),
        models.F("id"),
        condition=models.Q(hawk_processing_needed=True, hawk_hash__isnull=False),
        name=name,
    )


HAWK_PROCESSING_FIELDS = (
    "hawk_processing_needed",
    "hawk_hash",
    "hawk_request_count",
    "hawk_last_sent",
    "hawk_version",
)
