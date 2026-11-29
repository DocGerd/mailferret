"""The paging cursor: the current window and the position in it (A§2.6, T-14).

A cursor comes back from the model, so it is untrusted: it is size-capped before decoding, every
field is range-checked (``unpack``, before any command), and it is bound to the account, folder,
UIDVALIDITY and search it was made for (``claim``, once the folder is open). The binding is a
plain digest, not a MAC: it catches a cursor used for another search or account, and a forged one
can only move within its own mailbox's UID range.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from mailferret.limits import MAX_CURSOR_CHARS
from mailferret.query.errors import QueryError
from mailferret.query.windows import MAX_UID

_VERSION: Final = 2
SEEN_MAX: Final = 2**32 - 1


@dataclass(frozen=True, slots=True)
class Cursor:
    """Resume at candidate ``pos`` of window ``lo:hi``; ``last`` is the UID just before it.

    ``seen`` is ``digest`` of the candidates before ``pos`` when the window's order comes from the
    server (SORT) and so may differ between calls; 0 when the order is by UID.
    """

    uidnext: int
    lo: int
    hi: int
    pos: int
    last: int
    seen: int = 0


def digest(uids: Sequence[int]) -> int:
    """An order-free 32-bit digest of a set of UIDs."""
    text = ",".join(map(str, sorted(uids))).encode("ascii")
    return int.from_bytes(hashlib.sha256(text).digest()[:4], "big")


def binding(*parts: object) -> str:
    """A digest of what a cursor belongs to; parts must have a stable ``repr``."""
    text = json.dumps([repr(p) for p in parts], ensure_ascii=True).encode("ascii")
    return hashlib.sha256(text).hexdigest()[:16]


def encode(cursor: Cursor, bound: str) -> str:
    body = json.dumps(
        [
            _VERSION,
            bound,
            cursor.uidnext,
            cursor.lo,
            cursor.hi,
            cursor.pos,
            cursor.last,
            cursor.seen,
        ],
        separators=(",", ":"),
    )
    return base64.urlsafe_b64encode(body.encode("ascii")).decode("ascii").rstrip("=")


def _invalid() -> QueryError:
    return QueryError("invalid_input", detail="cursor")


def _uid(value: object, low: int = 0) -> int:
    if type(value) is not int or not low <= value <= MAX_UID:
        raise _invalid()
    return value


@dataclass(frozen=True, slots=True)
class Unpacked:
    """A cursor that is well formed but not yet known to belong to this search."""

    bound: str
    cursor: Cursor


def unpack(text: str, span: int) -> Unpacked:
    """The shape of ``text`` (size, encoding, field ranges), checked without any server state."""
    if not text or len(text) > MAX_CURSOR_CHARS or not text.isascii():
        raise _invalid()
    try:
        raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
        items = json.loads(raw)
    except (binascii.Error, ValueError):
        raise _invalid() from None
    if not isinstance(items, list) or len(items) != 8 or items[0] != _VERSION:
        raise _invalid()
    if type(items[1]) is not str:
        raise _invalid()
    uidnext = _uid(items[2], 2)
    lo, hi, pos, last = _uid(items[3], 1), _uid(items[4], 1), _uid(items[5]), _uid(items[6])
    seen = items[7]
    if type(seen) is not int or not 0 <= seen <= SEEN_MAX:
        raise _invalid()
    if not (lo <= hi < uidnext) or hi - lo + 1 > span or pos > hi - lo + 1:
        raise _invalid()
    if (pos == 0) != (last == 0) or (pos and not lo <= last <= hi):
        raise _invalid()
    return Unpacked(items[1], Cursor(uidnext, lo, hi, pos, last, seen))


def claim(unpacked: Unpacked, bound: str) -> Cursor:
    """The cursor, if it was made for the search ``bound`` describes."""
    if unpacked.bound != bound:
        raise _invalid()
    return unpacked.cursor


def decode(text: str, bound: str, span: int) -> Cursor:
    """The cursor ``text``, or ``QueryError`` if it is malformed, foreign or out of range."""
    return claim(unpack(text, span), bound)
