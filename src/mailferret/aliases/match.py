"""Exact and wildcard alias patterns, matched client-side only (T-09, A§2.6)."""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from typing import Final

from mailferret.aliases.idn import UNPRINTABLE_CATEGORIES, to_ascii, to_unicode
from mailferret.limits import MIN_PREFILTER_CHARS, Limits

_DEFAULT_LIMITS: Final = Limits()
_ACE: Final = "xn--"


@dataclass(frozen=True, slots=True)
class Pattern:
    text: str
    wildcard: bool


class PatternTooLongError(ValueError):
    """An L-23 breach: the server maps it to ``limit_exceeded``."""

    limit_id: Final = "L-23"


def compile_pattern(raw: str, limits: Limits = _DEFAULT_LIMITS) -> Pattern:
    """Validate and lower-case a pattern; ``*`` and ``?`` are the only metacharacters.

    Raises ``PatternTooLongError`` over L-23, checked again after lower-casing, which can
    lengthen the text. Raises a plain ``ValueError`` for an empty pattern, one with leading or
    trailing whitespace, or one with control, format, line/paragraph-separator, surrogate,
    private-use or unassigned characters:
    those can never match a plain address, so they are refused, not silently matched to nothing.
    """
    if not raw:
        raise ValueError("alias pattern is empty")
    if len(raw) > limits.max_query_chars:
        raise PatternTooLongError("alias pattern is too long")
    if raw[0].isspace() or raw[-1].isspace():
        raise ValueError("alias pattern has leading or trailing whitespace")
    if any(unicodedata.category(c) in UNPRINTABLE_CATEGORIES for c in raw):
        raise ValueError("alias pattern contains control or invisible characters")
    text = raw.lower()
    if len(text) > limits.max_query_chars:
        raise PatternTooLongError("alias pattern is too long")
    if any(not c.isascii() and c.lower().isascii() for c in raw):
        raise ValueError("alias pattern has a character that lower-cases to ASCII")
    return Pattern(text, "*" in text or "?" in text)


def glob_match(pattern: str, text: str) -> bool:
    """Iterative ``*``/``?`` match with no backtracking blow-up and no character classes."""
    p = t = 0
    star = -1
    mark = 0
    while t < len(text):
        if p < len(pattern) and pattern[p] == "*":
            star = p
            mark = t
            p += 1
        elif p < len(pattern) and (pattern[p] == "?" or pattern[p] == text[t]):
            p += 1
            t += 1
        elif star >= 0:
            p = star + 1
            mark += 1
            t = mark
        else:
            return False
    while p < len(pattern) and pattern[p] == "*":
        p += 1
    return p == len(pattern)


def _spellings(address: str) -> tuple[str, ...]:
    local, sep, domain = address.rpartition("@")
    if not sep:
        return (address,)
    forms = (to_ascii(domain), to_unicode(domain), domain)
    return tuple(dict.fromkeys(f"{local}@{form}" for form in forms))


def matches(pattern: Pattern, address: str) -> bool:
    """Whether ``address`` (already lower-case, as ``Alias.address`` is) satisfies ``pattern``.

    An exact pattern compares whole addresses; a wildcard pattern glob-matches them.

    The domain part matches in its A-label and U-label spelling alike; a wildcard pattern
    is never converted, so a wildcard cannot reach across spellings it does not name.
    """
    if pattern.wildcard:
        return any(glob_match(pattern.text, form) for form in _spellings(address))
    return _spellings(pattern.text)[0] == _spellings(address)[0]


def prefilter_fragment(pattern: Pattern) -> str | None:
    """The literal text for the server-side prefilter (A§2.6).

    An exact pattern is its own fragment. A wildcard yields its longest literal run when that
    has at least ``MIN_PREFILTER_CHARS`` characters, else ``None`` (no prefilter). The domain
    part can differ between its A-label and U-label spelling, so when the pattern could match
    either way (non-ASCII, ``xn--``, or a wildcard in the domain) only text up to the last
    ``@`` is eligible.

    A wildcard pattern with no ``@`` yields only the literal run before its first wildcard,
    which sits at the start of the address, in the unconverted local part.
    """
    text = pattern.text
    if pattern.wildcard and "@" not in text:
        head = text.replace("?", "*").split("*", 1)[0]
        return head if len(head) >= MIN_PREFILTER_CHARS else None
    at = text.rfind("@")
    if (
        not text.isascii()
        or _ACE in text
        or (pattern.wildcard and any(c in text[at + 1 :] for c in "*?"))
    ):
        if at < 0:
            return None
        text = text[: at + 1]
        if not pattern.wildcard:
            return text
    elif not pattern.wildcard:
        return text
    runs = [run for chunk in text.split("*") for run in chunk.split("?")]
    best = max(runs, key=len, default="")
    return best if len(best) >= MIN_PREFILTER_CHARS else None
