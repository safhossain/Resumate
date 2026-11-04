"""Backstop privacy scan for the ACC before it goes to a remote LLM.

The ACC is free text the user pastes or loads, so a sensitive value (name,
phone, email...) can slip into it even though the same value is marked
sensitive in the template. ``scrub_acc`` replaces every occurrence of a
sensitive value with the same neutral ``[KEY]`` marker the cover-letter flow
uses, and logs which keys it redacted (never the values).

Matching is case-insensitive and tolerant of whitespace differences. Values
that look like phone numbers also match with any separators between the
digits, so ``(437) 928-4709`` catches ``437.928.4709``.
"""

from __future__ import annotations

import re
from typing import Iterable, Mapping, Union

# KNOB sensitive_scan.min_len: shorter sensitive values are not scanned for in the ACC (too likely to hit ordinary words)
MIN_LEN = 4

Values = Union[Mapping[str, str], Iterable[tuple[str, str]]]

_PHONE_CHARS = re.compile(r"[\d\s().+\-]+")


def _pattern(value: str) -> re.Pattern | None:
    value = value.strip()
    if len(value) < MIN_LEN:
        return None
    digits = re.sub(r"\D", "", value)
    if _PHONE_CHARS.fullmatch(value) and len(digits) >= 7:
        return re.compile(r"(?<![\d(])\(?" + r"[\s().+\-]*".join(digits) + r"(?!\d)")
    return re.compile(r"\s+".join(map(re.escape, value.split())), re.IGNORECASE)


def _marker(key: str) -> str:
    # Same format as cover_letter._marker_for (knob cover_letter.marker).
    return f"[{key.upper()}]"


def redact(text: str, values: Values, *, skip: Iterable[str] = ()) -> tuple[str, list[str]]:
    """Return *text* with every sensitive value replaced by its marker, plus the keys hit."""
    pairs = list(values.items()) if isinstance(values, Mapping) else list(values)
    skip = set(skip)
    # Longest first, so "Jane Doe" is replaced before a separate "Jane" entry.
    pairs = sorted(
        ((k, v) for k, v in pairs if k not in skip and isinstance(v, str)),
        key=lambda kv: len(kv[1]),
        reverse=True,
    )
    hits: list[str] = []
    for key, value in pairs:
        pattern = _pattern(value)
        if pattern is None:
            continue
        text, n = pattern.subn(_marker(key), text)
        if n and key not in hits:
            hits.append(key)
    return text, hits


def scrub_acc(acc: str, values: Values, *, where: str, skip: Iterable[str] = ()) -> str:
    """Redact sensitive values from the ACC; log the redacted keys."""
    if not acc:
        return acc
    clean, hits = redact(acc, values, skip=skip)
    if hits:
        print(
            f"ACC SCAN [{where}]: redacted sensitive value(s) for "
            f"{', '.join(hits)} before the LLM call"
        )
    return clean
