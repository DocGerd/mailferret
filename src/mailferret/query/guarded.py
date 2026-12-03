"""Stdlib and alias parsing that hostile header values can crash, behind one guard (T-05, R§11).

``email.utils.getaddresses`` recurses on repeated group syntax and raises ``RecursionError`` on a
value well under `L-05`. Any failure here means the value could not be parsed: the caller keeps
the message and notes it.
"""

from __future__ import annotations

from email.utils import getaddresses

from mailferret.aliases import AliasRules, HeaderInput, Resolution, resolve_alias
from mailferret.limits import Limits
from mailferret.query.errors import Note


def guarded_getaddresses(text: str) -> list[tuple[str, str]] | None:
    """The (name, address) pairs of ``text``, or ``None`` if the parser failed."""
    try:
        return getaddresses([text])
    except Exception:  # RecursionError and whatever else a hostile value finds
        return None


def guarded_resolve_alias(
    headers: HeaderInput, rules: AliasRules, limits: Limits
) -> Resolution | None:
    """``resolve_alias``, or ``None`` if the headers could not be parsed."""
    try:
        return resolve_alias(headers, rules, limits)
    except Exception:
        return None


def alias_notes(resolution: Resolution) -> list[Note]:
    """Facts about one resolved alias that are not an incomplete scan (A§2.6, T-XX1, T-XX2)."""
    found: list[Note] = []
    if resolution.conflict:
        found.append(Note("alias_conflict"))
    if resolution.alias is not None and resolution.alias.confusable:
        found.append(Note("alias_confusable"))
    if resolution.received_cut:
        found.append(Note("limit_exceeded", "L-90"))
    return found
