"""Typed constructors for the pyiceberg row filters used in this codebase.

pyiceberg 0.12 declares its expression classes through ``__new__`` in a way mypy misreads; the
``type: ignore`` comments live here instead of at every call site.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date

from pyiceberg.expressions import BooleanExpression, GreaterThanOrEqual, In


def col_in(column: str, values: Iterable[date | str | int]) -> BooleanExpression:
    literals = [v.isoformat() if isinstance(v, date) else v for v in values]
    return In(column, literals=literals)  # type: ignore[call-arg,misc,unused-ignore]


def col_ge(column: str, value: date | str | int) -> BooleanExpression:
    literal = value.isoformat() if isinstance(value, date) else value
    return GreaterThanOrEqual(column, value=literal)  # type: ignore[call-arg,misc,unused-ignore]
