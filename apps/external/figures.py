"""Figures in v2: a value that was not reported is null, and a reported zero is 0.

v1 conflates the two: `round_and_remove_zero` and `rounded_figure_expr` turn a 0 into null, so a
reported zero reads as missing. v2 keeps the distinction in every response and export, rounded
figures included. The rounding rule itself is v1's, reused, so a non-zero rounded figure is the same
number on both versions.
"""

from django.db import models
from django.db.models import Case, Q, Value, When
from rest_framework import serializers

from utils.common import round_and_remove_zero
from utils.db import rounded_figure_expr


def round_figure(value):
    """Round a figure as v1 does, keeping a reported 0 as 0 and an unreported value as None."""
    if value is None:
        return None
    if value == 0:
        return 0
    return round_and_remove_zero(value)


def rounded_figure(field_name):
    """DB-side `round_figure`: null stays null, 0 stays 0, anything else rounds as v1."""
    return Case(
        When(Q(**{f"{field_name}__isnull": True}), then=Value(None, output_field=models.IntegerField())),
        When(Q(**{field_name: 0}), then=Value(0, output_field=models.IntegerField())),
        default=rounded_figure_expr(field_name),
        output_field=models.IntegerField(),
    )


class RoundedFigureField(serializers.IntegerField):
    """A serializer field publishing the rounded form of a raw figure: `round_figure`.

        idps_rounded = RoundedFigureField(source="total_displacement")

    DRF passes a None through without calling `to_representation`, so an unreported figure is null.
    """

    def __init__(self, **kwargs):
        kwargs.setdefault("read_only", True)
        kwargs.setdefault("allow_null", True)
        super().__init__(**kwargs)

    def to_representation(self, value):
        return round_figure(super().to_representation(value))
