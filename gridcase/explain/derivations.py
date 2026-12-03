"""Bounded arithmetic for ask-box prose only (not investigation explanations).

Operands come exclusively from cited outputs: now/expected or value/expected in
one object; sibling columns (now, expected, value) supply only totals and shares. Never mix
operands across receipts: series, filters and representative hours can differ. Metadata,
booleans, effect sizes, arbitrary subsets and chained calculations are excluded.
Ratios require 'times'/'x'; percentages allow relative change or a share of the
complete sibling column; differences and totals require those words in the prose.
No denominator may be zero. Each column is limited to 128 operands.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterator
from typing import Any, TypeGuard

from gridcase.ledger.schema import Receipt

MEASURES = ("now", "expected", "value")
MAX_OPERANDS = 128
DIFFERENCE = re.compile(
    r"\b(?:gap|difference|change|rose|fell|more|less|higher|lower|up|down|increase|decrease)\b",
    re.I,
)
TOTAL = re.compile(r"\b(?:total|combined|sum|altogether)\b", re.I)


def _number(value: Any) -> TypeGuard[int | float]:
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)


def _groups(obj: Any) -> Iterator[tuple[list[float], bool]]:
    if isinstance(obj, dict):
        for current in ("now", "value"):
            a, b = obj.get(current), obj.get("expected")
            if _number(a) and _number(b):
                yield [float(a), float(b)], False
        for key, value in obj.items():
            if key not in {"limits", "filters", "window", "metadata"}:
                yield from _groups(value)
    elif isinstance(obj, list):
        if 1 < len(obj) <= MAX_OPERANDS and all(isinstance(row, dict) for row in obj):
            for key in MEASURES:
                # Missing values must not silently reduce a share's denominator.
                if all(_number(row.get(key)) for row in obj):
                    yield [float(row[key]) for row in obj], True
        for row in obj:
            yield from _groups(row)


def candidates(receipts: list[Receipt], kind: str, text: str) -> Iterator[float]:
    """Yield a single permitted operation on original operands, never derived operands."""
    groups = [group for receipt in receipts for group in _groups(receipt.output)]
    for values, sibling_column in groups:
        if len(values) > MAX_OPERANDS:
            continue
        if sibling_column:
            total = sum(values)
            if kind == "percent" and total > 0 and all(v >= 0 for v in values):
                yield from (100 * v / total for v in values)
            if kind == "number" and TOTAL.search(text):
                yield total
            # A different segment is never this segment's usual level.
            continue
        if kind == "number" and not DIFFERENCE.search(text):
            continue
        for i, a in enumerate(values):
            for j, b in enumerate(values):
                if i == j:
                    continue
                if kind == "number":
                    yield a - b
                elif b != 0:
                    if kind == "ratio":
                        yield a / b
                    elif kind == "percent":
                        yield 100 * (a - b) / b
