"""Windowed UID ranges: no SEARCH or SORT response line exceeds `L-20` (A§2.6, T-08).

Without ESEARCH a match set is one line, one number per match. A window of ``span`` UIDs holds
at most ``span`` matches, so a span sized from `L-20` bounds the line whatever the mailbox holds.
`L-20` is never raised to fit a response.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Final

from mailferret.limits import Limits
from mailferret.query.errors import QueryError

UID_BYTES: Final = 11  # a space and ten digits
LINE_FRAMING_BYTES: Final = 16  # "* SEARCH" / "* SORT" with room to spare
MAX_UID: Final = 2**32 - 1


def window_span(limits: Limits) -> int:
    """UIDs per window; raises when `L-20` cannot hold even one match."""
    span = (limits.max_line_bytes - LINE_FRAMING_BYTES) // UID_BYTES
    if span < 1:
        raise QueryError("limit_exceeded", "L-20")
    return span


def window_below(top: int, span: int) -> tuple[int, int] | None:
    """The window ending at ``top``, or ``None`` when no UID is left."""
    if top < 1:
        return None
    return max(1, top - span + 1), top


def windows(uidnext: int, span: int) -> Iterator[tuple[int, int]]:
    """``(lo, hi)`` windows covering UIDs below ``uidnext``, newest first."""
    top = uidnext - 1
    while (window := window_below(top, span)) is not None:
        yield window
        top = window[0] - 1
