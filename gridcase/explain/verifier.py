"""Verifier: a claim survives only if every receipt it cites exists and every number in its
text appears (±1%) somewhere in those receipts' outputs. Uncited claims are kept as
`inferred`. Dates and clock times are not treated as numbers."""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from gridcase.explain.schema import Claim, Conclusion
from gridcase.ledger.schema import Receipt

_MONTH = (
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?"
    r"|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
)
_DAY = r"\d{1,2}(?:st|nd|rd|th)?"
DATE_LIKE = re.compile(
    r"\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?Z?)?"  # 2026-10-03, 2026-10-03T19:00
    r"|\b\d{1,2}:\d{2}(?::\d{2})?\b"  # 19:00, 19:00:00
    rf"|\b{_MONTH}\.?\s+{_DAY}\b(?:,?\s+\d{{4}})?"  # Oct 3, October 3rd, Sep. 29, 2026
    rf"|\b{_DAY}\s+{_MONTH}\b\.?(?:,?\s+\d{{4}})?"  # 3 October
    r"|\b\d{1,2}\s?(?i:am|pm|a\.m\.|p\.m\.)"  # 7pm, 11 am
)
NUMBER = re.compile(
    r"(?P<n>-?\d{1,3}(?:,\d{3})+(?:\.\d+)?|-?\d+(?:\.\d+)?)"
    r"(?:\s?(?P<s>k|K|M|B|bn|thousand|million|billion)\b)?"
)
TOLERANCE = 0.01
SCALE = {
    "k": 1e3,
    "K": 1e3,
    "thousand": 1e3,
    "M": 1e6,
    "million": 1e6,
    "B": 1e9,
    "bn": 1e9,
    "billion": 1e9,
}


def number_tokens(text: str) -> list[tuple[float, float]]:
    """Each number in the text with the rounding it was written at: '$2.9M' is 2,900,000 give
    or take 50,000 (half its last digit); plain numbers carry no extra rounding."""
    cleaned = DATE_LIKE.sub(" ", text)
    out: list[tuple[float, float]] = []
    for m in NUMBER.finditer(cleaned):
        raw = m.group("n").replace(",", "")
        scale = SCALE.get(m.group("s") or "", 1.0)
        decimals = len(raw.split(".")[1]) if "." in raw else 0
        slack = 0.5 * 10**-decimals * scale if scale != 1.0 else 0.0
        out.append((float(raw) * scale, slack))
    return out


def numbers_in(text: str) -> list[float]:
    return [v for v, _ in number_tokens(text)]


def _flatten(obj: Any, out: list[float]) -> None:
    if isinstance(obj, bool):
        return
    if isinstance(obj, int | float):
        out.append(float(obj))
        if 0 <= obj <= 1:
            out.append(float(obj) * 100)  # shares may be written as percentages
    elif isinstance(obj, dict):
        for v in obj.values():
            _flatten(v, out)
    elif isinstance(obj, list | tuple):
        for v in obj:
            _flatten(v, out)


def _labels(obj: Any, out: set[str]) -> None:
    """Strings in the evidence that contain digits (segment and market names like '$100-1k')."""
    if isinstance(obj, str):
        if any(ch.isdigit() for ch in obj) and len(obj) <= 200:
            out.add(obj)
    elif isinstance(obj, dict):
        for v in obj.values():
            _labels(v, out)
    elif isinstance(obj, list | tuple):
        for v in obj:
            _labels(v, out)


def _without_labels(text: str, labels: set[str]) -> str:
    """Quoting a label from the evidence is not asserting its numbers."""
    for label in sorted(labels, key=len, reverse=True):
        text = text.replace(label, " ")
    return text


def _matches(
    n: float, values: Iterable[float], slack: float = 0.0, *, round_small: bool = True
) -> bool:
    """Prose drops signs ("fell 8,236" for -8236), so magnitudes are compared; `slack` is the
    rounding the number was written at ($2.9M)."""
    a = abs(n)
    for v in values:
        b = abs(v)
        if a == b or abs(a - b) <= slack:
            return True
        if abs(a - b) <= TOLERANCE * max(a, b, 1e-9):
            return True
        if round_small and abs(a - b) < 0.5 and b < 100:  # rounding to whole units on small numbers
            return True
    return False


def _fmt(n: float) -> str:
    return str(int(n)) if n.is_integer() else str(n)


def verify(
    conclusion: Conclusion,
    receipts: dict[str, Receipt],
    drop_uncited_numbers: bool = False,
    *,
    allow_derivations: bool = False,
) -> tuple[Conclusion, list[str]]:
    """drop_uncited_numbers: an uncited sentence that states a figure is dropped instead of
    kept as inferred (the question box: interpretation may explain, not assert numbers).
    allow_derivations opts the ask box into bounded arithmetic and written precision;
    other callers retain the original matching policy. See derivations.py.
    """
    kept: list[Claim] = []
    dropped: list[str] = []
    for c in conclusion.claims:
        if not c.receipt_ids:
            if drop_uncited_numbers and numbers_in(
                _ask_numeric_prose(c.text) if allow_derivations else c.text
            ):
                dropped.append(f"{c.text[:60]}: states a number without evidence")
                continue
            kept.append(c.model_copy(update={"tier": "inferred"}))
            continue
        missing = [rid for rid in c.receipt_ids if rid not in receipts]
        if missing:
            dropped.append(f"{c.text[:60]}: unknown receipt {missing[0]}")
            continue
        values: list[float] = []
        for rid in c.receipt_ids:
            _flatten(receipts[rid].output, values)
            effect = receipts[rid].effect_size
            if effect is not None:
                values.append(float(effect))
        labels: set[str] = set()
        for rid in c.receipt_ids:
            _labels(receipts[rid].output, labels)
        text = _without_labels(c.text, labels)
        if allow_derivations:
            bad = _unsupported_ask_numbers(text, values, [receipts[r] for r in c.receipt_ids])
        else:
            bad = [n for n, slack in number_tokens(text) if not _matches(n, values, slack)]
        if bad:
            dropped.append(f"{c.text[:60]}: number {_fmt(bad[0])} not in cited receipts")
            continue
        kept.append(c)
    return conclusion.model_copy(update={"claims": kept}), dropped


def _unsupported_ask_numbers(text: str, values: list[float], cited: list[Receipt]) -> list[float]:
    from gridcase.explain.derivations import candidates

    cleaned = DATE_LIKE.sub(" ", _ask_numeric_prose(text))
    bad = []
    for match in NUMBER.finditer(cleaned):
        raw = match.group("n").replace(",", "")
        scale = SCALE.get(match.group("s") or "", 1.0)
        decimals = len(raw.split(".")[1]) if "." in raw else 0
        n, slack = float(raw) * scale, 0.5 * 10**-decimals * scale
        suffix = cleaned[match.end() :]
        kind = (
            "ratio"
            if re.match(r"\s*(?:times\b|x\b|×)", suffix, re.I)
            else "percent"
            if re.match(r"\s*(?:%|percent\b)", suffix, re.I)
            else "number"
        )
        if not _matches(n, values, slack, round_small=False) and not _matches(
            n, candidates(cited, kind, text), slack, round_small=False
        ):
            bad.append(n)
    return bad


_WORD_NUMBERS = {
    word: str(i)
    for i, word in enumerate(
        [
            "zero",
            "one",
            "two",
            "three",
            "four",
            "five",
            "six",
            "seven",
            "eight",
            "nine",
            "ten",
            "eleven",
            "twelve",
            "thirteen",
            "fourteen",
            "fifteen",
            "sixteen",
            "seventeen",
            "eighteen",
            "nineteen",
            "twenty",
        ]
    )
}
_WORD_VALUES = {word: int(value) for word, value in _WORD_NUMBERS.items()}
_WORD_VALUES.update(
    dict(
        zip(
            ["thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"],
            [30, 40, 50, 60, 70, 80, 90],
            strict=True,
        )
    )
)
_WORD_VALUES.update(hundred=100, thousand=1000, million=1000000, billion=1000000000)
_WORD = "(?:" + "|".join(_WORD_VALUES) + ")"
_WORD_NUMBER = re.compile(
    rf"\b({_WORD}(?:[- ]+(?:and[- ]+)?{_WORD})*)(?=\s+(?:times|percent|x)\b)", re.I
)


def _ask_numeric_prose(text: str) -> str:
    """Worded multipliers/percentages must pass the same checks, as complete phrases."""

    def replace(match: re.Match[str]) -> str:
        total, current = 0, 0
        for word in re.split(r"[- ]+", match.group(1).lower()):
            if word == "and":
                continue
            value = _WORD_VALUES[word]
            if value >= 1000:
                total += (current or 1) * value
                current = 0
            elif value == 100:
                current = (current or 1) * value
            else:
                current += value
        return str(total + current)

    text = re.sub(r"\btwice\b", "2 times", text, flags=re.I)
    text = re.sub(r"\bthrice\b", "3 times", text, flags=re.I)
    return _WORD_NUMBER.sub(replace, text)
