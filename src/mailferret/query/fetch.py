"""Batched FETCH sized to the per-command caps, isolating a message the parser cannot read.

A batch is at most `L-25` UIDs and at most what ``max_messages`` allows for its literal item, so
its unclamped total fits under `L-26` and its lines under `L-32` (A§2.2). A response that breaches
a cap is hostile and is not retried: the session is gone. A response that arrives whole but that
imapclient cannot parse (``ServerError`` with the session kept) is split until the one message at
fault is found.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from mailferret.imap import (
    CommandRejected,
    LiteralItem,
    ReadOnlySession,
    ServerError,
    fetch_caps,
    max_messages,
)
from mailferret.limits import Limits
from mailferret.query.deadline import Deadline


@dataclass(slots=True)
class FetchResult:
    """``failed`` could not be read; ``skipped`` was not asked (deadline, or no batch fits)."""

    data: dict[int, dict[bytes, Any]] = field(default_factory=dict)
    failed: set[int] = field(default_factory=set)
    skipped: list[int] = field(default_factory=list)


def fetch_literal(fields: dict[bytes, Any], key: bytes) -> bytes | None:
    """The literal of a fetch item, named case-insensitively; ``None`` when absent or not one."""
    for name, value in fields.items():
        if isinstance(name, bytes) and name.upper() == key and isinstance(value, bytes):
            return value
    return None


def batch_size(limits: Limits, item: LiteralItem | None) -> int:
    """UIDs per FETCH; 0 when not even one message fits under `L-26` (a `limit_exceeded` note)."""
    return max(0, min(limits.fetch_batch_size, max_messages(limits, item)))


def fetch_batched(
    session: ReadOnlySession,
    uids: Sequence[int],
    items: list[str],
    item: LiteralItem | None,
    limits: Limits,
    deadline: Deadline | None = None,
) -> FetchResult:
    """FETCH ``items`` for ``uids`` in order; ``item`` is the literal item among them, if any."""
    result = FetchResult()
    size = batch_size(limits, item)
    if size == 0:
        result.skipped.extend(uids)
        return result
    for start in range(0, len(uids), size):
        if deadline is not None and deadline.near():
            result.skipped.extend(uids[start:])
            break
        _fetch(session, list(uids[start : start + size]), items, item, limits, result)
    return result


def _fetch(
    session: ReadOnlySession,
    chunk: list[int],
    items: list[str],
    item: LiteralItem | None,
    limits: Limits,
    result: FetchResult,
) -> None:
    try:
        data = session.fetch(chunk, items, caps=fetch_caps(limits, item, len(chunk)))
    except CommandRejected:
        result.failed.update(chunk)
        return
    except ServerError as exc:
        if not exc.session_usable:
            raise
        if len(chunk) == 1:
            result.failed.update(chunk)
            return
        middle = len(chunk) // 2
        _fetch(session, chunk[:middle], items, item, limits, result)
        _fetch(session, chunk[middle:], items, item, limits, result)
        return
    for uid, fields in data.items():
        if type(uid) is int and uid in chunk and isinstance(fields, dict):
            result.data[uid] = fields
