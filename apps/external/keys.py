"""Fixed values as stable keys.

A fixed value (a cause, a unit, a classification) is sent in JSON and accepted by filters as its
key, such as `DISASTER`, and an export shows its readable label, such as `Disaster`. The key is what
a client codes against, so it must not change when a label is reworded.

A key set is given as one of:

- an enum class whose members carry `name` (the key), `value` (what is stored) and, optionally,
  `label` (django_enumfield's enums do);
- a dict of key -> stored value;
- a callable returning either, read each time it is needed, for key sets kept in the database.
"""

import enum


def is_static(keys) -> bool:
    """Whether the key set is known without a database read, so it can be published in the schema."""
    return not callable(keys) or isinstance(keys, type)


def _members(keys):
    if callable(keys) and not isinstance(keys, type):
        keys = keys()
    return keys


def resolve_keys(keys) -> dict:
    """Key -> stored value."""
    keys = _members(keys)
    if isinstance(keys, dict):
        return dict(keys)
    return {member.name: member.value for member in keys}


def resolve_labels(keys, labels=None) -> dict:
    """Key -> readable label.

    `labels` (a dict, or a callable returning one) overrides; otherwise an enum member's `label` is
    used, and a key with neither is shown as itself.
    """
    if labels is not None:
        return dict(_members(labels))
    keys = _members(keys)
    if isinstance(keys, dict):
        return {key: key for key in keys}
    return {member.name: str(getattr(member, "label", member.name)) for member in keys}


def stored_value(value):
    """The stored form of a value read from a model: an enum member's `value`, anything else as is."""
    return value.value if isinstance(value, enum.Enum) else value


def key_for(keys, value) -> str:
    """The key of a stored value. A value with no key is a server error, never silently published."""
    value = stored_value(value)
    for key, candidate in resolve_keys(keys).items():
        if candidate == value:
            return key
    raise ValueError(f"No key for stored value {value!r}.")


def label_for(keys, value, labels=None) -> str:
    """The readable label of a stored value, for exports."""
    return resolve_labels(keys, labels)[key_for(keys, value)]
