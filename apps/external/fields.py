from drf_spectacular.drainage import set_override
from rest_framework import serializers

from apps.external.keys import is_static, key_for, label_for, resolve_keys, resolve_labels


class KeyField(serializers.Field):
    """A fixed value published as its stable key: a stored `1` reads `"DISASTER"`.

        cause = KeyField(keys=CRISIS_TYPE_PUBLIC)

    `keys` takes the same forms as `KeyFilter`'s, so a response and the filter that selects it
    speak the same keys. A stored value with no key raises: it means the queryset let through a
    value the endpoint does not publish (such as a cause of Other), which must not reach a client.
    A null stays null. A static key set is published as an enum in the schema.
    """

    def __init__(self, *, keys, **kwargs):
        kwargs.setdefault("read_only", True)
        kwargs.setdefault("allow_null", True)
        super().__init__(**kwargs)
        self.keys = keys
        if is_static(keys):
            set_override(self, "field", {"type": "string", "enum": self.get_schema_choices()})

    def get_schema_choices(self):
        return list(resolve_keys(self.keys))

    def to_representation(self, value):
        return key_for(self.keys, value)


class LabelField(KeyField):
    """A fixed value published as its readable label, for exports: a stored `1` reads `"Disaster"`.

    The label comes from the enum member's `label`, or from `labels` (a dict of key -> label, or a
    callable returning one) for a key set that carries none.
    """

    def __init__(self, *, keys, labels=None, **kwargs):
        self.labels = labels
        super().__init__(keys=keys, **kwargs)

    def get_schema_choices(self):
        return list(resolve_labels(self.keys, self.labels).values())

    def to_representation(self, value):
        return label_for(self.keys, value, self.labels)
