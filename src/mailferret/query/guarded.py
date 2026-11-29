"""Stdlib and alias parsing that hostile header values can crash, behind one guard (T-05, R§11).

``email.utils.getaddresses`` recurses on repeated group syntax and raises ``RecursionError`` on a
value well under `L-05`. Any failure here means the value could not be parsed: the caller keeps
the message and notes it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from email.utils import getaddresses

from mailferret.aliases import AliasRules, Resolution, resolve_alias
from mailferret.limits import Limits


def guarded_getaddresses(text: str) -> list[tuple[str, str]] | None:
    """The (name, address) pairs of ``text``, or ``None`` if the parser failed."""
    try:
        return getaddresses([text])
    except Exception:  # RecursionError and whatever else a hostile value finds
        return None


def guarded_resolve_alias(
    headers: Mapping[str, Sequence[str | bytes]], rules: AliasRules, limits: Limits
) -> Resolution | None:
    """``resolve_alias``, or ``None`` if the headers could not be parsed."""
    try:
        return resolve_alias(headers, rules, limits)
    except Exception:
        return None
