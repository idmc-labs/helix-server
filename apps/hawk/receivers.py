"""
Keeps `hawk_hash` in step with entity saves. Paths that skip save signals (QuerySet.update,
bulk_create, bulk_update) call `apps.hawk.jobs.recompute_hawk_hash` themselves.
"""

from django.db.models.signals import m2m_changed, post_save

from apps.hawk.jobs import FILL_EVENT_NARRATIVE, HAWK_JOBS, get_job_for_model, recompute_hawk_hash
from apps.hawk.models import HAWK_PROCESSING_FIELDS


def _recompute_instance(instance):
    manager = type(instance)._default_manager
    if recompute_hawk_hash(manager.filter(pk=instance.pk)):
        values = manager.values(*HAWK_PROCESSING_FIELDS).get(pk=instance.pk)
        for field, value in values.items():
            setattr(instance, field, value)


def hawk_input_saved(sender, instance, raw=False, update_fields=None, **kwargs):
    if raw:
        return
    job = get_job_for_model(sender)
    if update_fields is not None and job.input_fields.isdisjoint(update_fields):
        return
    _recompute_instance(instance)


def event_countries_changed(sender, instance, action, reverse, pk_set, **kwargs):
    if not reverse:
        if action in ("post_add", "post_remove", "post_clear"):
            _recompute_instance(instance)
        return

    # Reverse side: `instance` is a Country and `pk_set` holds event ids.
    Event = HAWK_JOBS[FILL_EVENT_NARRATIVE].model
    if action == "pre_clear":
        instance._hawk_cleared_event_ids = list(
            sender.objects.filter(country_id=instance.pk).values_list("event_id", flat=True)
        )
        return
    if action == "post_clear":
        pk_set = instance.__dict__.pop("_hawk_cleared_event_ids", None)
    elif action not in ("post_add", "post_remove"):
        return
    if pk_set:
        recompute_hawk_hash(Event._default_manager.filter(pk__in=pk_set))


def connect():
    for job in HAWK_JOBS.values():
        post_save.connect(hawk_input_saved, sender=job.model, dispatch_uid=f"hawk_input_saved_{job.name}")
    m2m_changed.connect(
        event_countries_changed,
        sender=HAWK_JOBS[FILL_EVENT_NARRATIVE].model.countries.through,
        dispatch_uid="hawk_event_countries_changed",
    )
