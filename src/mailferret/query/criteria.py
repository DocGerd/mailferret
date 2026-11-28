"""Search criteria as an imapclient list, never a raw string (T-09, A§2.6).

Every user text goes out as an IMAP literal: a literal has no escaping rules, so no text can
close a quoted string, open a group, announce a literal of its own or add a key. Keywords, dates
and header names are fixed or validated.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, fields
from datetime import date, datetime
from typing import Any, Final

from imapclient.imapclient import literal  # type: ignore[import-untyped]

from mailferret.aliases import (
    AliasRules,
    Pattern,
    PatternTooLongError,
    compile_pattern,
    prefilter_fragment,
)
from mailferret.limits import Limits
from mailferret.query.errors import QueryError

_TEXT_FIELDS: Final = (
    ("sender", "FROM"),
    ("to", "TO"),
    ("cc", "CC"),
    ("subject", "SUBJECT"),
    ("body", "BODY"),
)
_CONTROL: Final = re.compile(r"[\x00-\x1f\x7f-\x9f]")


@dataclass(frozen=True, slots=True)
class SearchFilters:
    """What the caller asked for; each field that is set counts once toward `L-24`."""

    sender: str | None = None
    to: str | None = None
    cc: str | None = None
    subject: str | None = None
    body: str | None = None
    since: date | None = None
    before: date | None = None
    unseen: bool = False
    flagged: bool = False
    has_attachment: bool = False
    alias: str | None = None

    def count(self) -> int:
        return sum(1 for f in fields(self) if getattr(self, f.name) not in (None, False))


@dataclass(frozen=True, slots=True)
class BuiltCriteria:
    """The server-side keys, the charset they need and the client-side post-filters."""

    keys: tuple[Any, ...]
    charset: str | None
    alias: Pattern | None
    alias_headers: tuple[str, ...]
    has_attachment: bool

    @property
    def post_filtered(self) -> bool:
        return self.alias is not None or self.has_attachment


def _text(value: str, limits: Limits) -> bytes:
    if not value or _CONTROL.search(value):
        raise QueryError("invalid_input", detail="search text")
    if len(value) > limits.max_query_chars:
        raise QueryError("limit_exceeded", "L-23")
    try:
        return value.encode("utf-8")
    except UnicodeEncodeError:
        raise QueryError("invalid_input", detail="search text") from None


def _day(value: date) -> date:
    return value.date() if isinstance(value, datetime) else value


def _any_header(names: tuple[str, ...], fragment: bytes) -> list[Any]:
    """``OR HEADER a x OR HEADER b x HEADER c x``: flat, so no literal ends a group."""
    out: list[Any] = []
    for index, name in enumerate(names):
        if index < len(names) - 1:
            out.append("OR")
        out.extend(["HEADER", name, literal(fragment)])
    return out


def _prefilter(pattern: Pattern, rules: AliasRules, limits: Limits) -> list[Any]:
    fragment = prefilter_fragment(pattern)
    # A non-ASCII fragment is not prefiltered: HEADER search folds ASCII case only, so a
    # lower-cased fragment could miss the message.
    if fragment is None or not fragment.isascii() or _CONTROL.search(fragment):
        return []
    if len(fragment) > limits.max_query_chars:
        raise QueryError("limit_exceeded", "L-23")
    return _any_header(rules.header_priority, fragment.encode("ascii"))


def build_criteria(
    filters: SearchFilters, rules: AliasRules, limits: Limits | None = None
) -> BuiltCriteria:
    """Validate ``filters`` (`L-23`, `L-24`) and build the server-side keys."""
    limits = limits or Limits()
    if filters.count() > limits.max_criteria:
        raise QueryError("limit_exceeded", "L-24")
    keys: list[Any] = []
    non_ascii = False
    for attr, keyword in _TEXT_FIELDS:
        value = getattr(filters, attr)
        if value is not None:
            data = _text(value, limits)
            non_ascii = non_ascii or not value.isascii()
            keys.extend([keyword, literal(data)])
    if filters.since is not None:
        keys.extend(["SINCE", _day(filters.since)])
    if filters.before is not None:
        keys.extend(["BEFORE", _day(filters.before)])
    if filters.unseen:
        keys.append("UNSEEN")
    if filters.flagged:
        keys.append("FLAGGED")
    pattern: Pattern | None = None
    headers: tuple[str, ...] = ()
    if filters.alias is not None:
        if not rules.enabled:
            raise QueryError("invalid_input", detail="aliases are not configured")
        try:
            pattern = compile_pattern(filters.alias, limits)
        except PatternTooLongError:
            raise QueryError("limit_exceeded", "L-23") from None
        except ValueError:
            raise QueryError("invalid_input", detail="alias pattern") from None
        headers = rules.header_priority
        keys.extend(_prefilter(pattern, rules, limits))
    return BuiltCriteria(
        tuple(keys), "UTF-8" if non_ascii else None, pattern, headers, filters.has_attachment
    )
