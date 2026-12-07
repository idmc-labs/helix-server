"""Fixed values are published as stable keys in JSON and as readable labels in exports."""

from django.test import SimpleTestCase
from drf_spectacular.drainage import get_override
from rest_framework import serializers

from apps.external.fields import KeyField, LabelField
from apps.external.filters import KeyFilter
from apps.external.keys import key_for, label_for, resolve_keys, resolve_labels
from apps.gidd.enums import CRISIS_TYPE_PUBLIC

UNITS = {"PERSON": 0, "HOUSEHOLD": 1}


class CauseSerializer(serializers.Serializer):
    cause = KeyField(keys=CRISIS_TYPE_PUBLIC)
    cause_label = LabelField(source="cause", keys=CRISIS_TYPE_PUBLIC)


class TestKeys(SimpleTestCase):
    def test_resolve_from_enum_dict_and_callable(self):
        expected = {"CONFLICT": 0, "DISASTER": 1}
        self.assertEqual(resolve_keys(CRISIS_TYPE_PUBLIC), expected)
        self.assertEqual(resolve_keys(dict(expected)), expected)
        self.assertEqual(resolve_keys(lambda: dict(expected)), expected)

    def test_labels(self):
        self.assertEqual(resolve_labels(CRISIS_TYPE_PUBLIC), {"CONFLICT": "Conflict", "DISASTER": "Disaster"})
        self.assertEqual(resolve_labels(UNITS), {"PERSON": "PERSON", "HOUSEHOLD": "HOUSEHOLD"})
        self.assertEqual(resolve_labels(UNITS, labels={"PERSON": "People"})["PERSON"], "People")

    def test_key_and_label_for_a_stored_value_or_member(self):
        for value in (1, CRISIS_TYPE_PUBLIC.DISASTER):
            with self.subTest(value=value):
                self.assertEqual(key_for(CRISIS_TYPE_PUBLIC, value), "DISASTER")
                self.assertEqual(label_for(CRISIS_TYPE_PUBLIC, value), "Disaster")

    def test_value_without_a_key_is_an_error(self):
        with self.assertRaisesMessage(ValueError, "No key for stored value 2."):
            key_for(CRISIS_TYPE_PUBLIC, 2)  # Other, which v2 does not publish


class TestKeyFields(SimpleTestCase):
    def test_json_carries_key_and_export_carries_label(self):
        self.assertEqual(CauseSerializer({"cause": 0}).data, {"cause": "CONFLICT", "cause_label": "Conflict"})

    def test_null_stays_null(self):
        self.assertEqual(CauseSerializer({"cause": None}).data, {"cause": None, "cause_label": None})

    def test_unpublished_value_raises(self):
        with self.assertRaises(ValueError):
            CauseSerializer({"cause": 2}).data

    def test_read_only_and_nullable_by_default(self):
        field = KeyField(keys=UNITS)
        self.assertTrue(field.read_only)
        self.assertTrue(field.allow_null)

    def test_schema_enum_for_static_keys(self):
        self.assertEqual(
            get_override(KeyField(keys=CRISIS_TYPE_PUBLIC), "field"), {"type": "string", "enum": ["CONFLICT", "DISASTER"]}
        )
        self.assertEqual(
            get_override(LabelField(keys=CRISIS_TYPE_PUBLIC), "field"), {"type": "string", "enum": ["Conflict", "Disaster"]}
        )
        self.assertIsNone(get_override(KeyField(keys=lambda: UNITS), "field"))

    def test_filter_publishes_the_same_enum(self):
        self.assertEqual(
            get_override(KeyFilter(keys=CRISIS_TYPE_PUBLIC), "field"), {"type": "string", "enum": ["CONFLICT", "DISASTER"]}
        )
        self.assertIsNone(get_override(KeyFilter(keys=CRISIS_TYPE_PUBLIC, multiple=True), "field"))
