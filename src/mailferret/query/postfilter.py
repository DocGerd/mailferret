"""The has-attachment and alias post-filters over a bounded candidate chunk (A§2.6).

The server-side SEARCH only narrows the set; a message has one alias, the first qualifying
address in ``header_priority`` order, and ``search`` matches only that alias, so an address that
passed the ``OR HEADER`` prefilter as a second address or in a lower-priority header is dropped
here. The scan never reports "no match" for a message it could not read: it says so in a note.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Final

from mailferret.aliases import AliasRules, matches
from mailferret.content.mime import parse_bodystructure
from mailferret.imap import LiteralItem, ReadOnlySession
from mailferret.limits import Limits
from mailferret.query.criteria import BuiltCriteria
from mailferret.query.deadline import Deadline
from mailferret.query.errors import Note
from mailferret.query.fetch import batch_size, fetch_batched
from mailferret.query.guarded import guarded_resolve_alias

# The guard's atom class for a header name in a section list; anything else is quoted.
_ATOM: Final = re.compile(r"[A-Za-z0-9!#$&'+\-./;<=>?@^_`|~]+")
_FIELDS_KEY: Final = b"BODY[HEADER.FIELDS"


@dataclass(frozen=True, slots=True)
class Verdict:
    """``evaluated`` is false for a candidate the scan did not reach (deadline)."""

    uid: int
    keep: bool
    evaluated: bool = True


def header_item(names: tuple[str, ...]) -> str:
    quoted = [n if _ATOM.fullmatch(n) else f'"{n}"' for n in names]
    return f"BODY.PEEK[HEADER.FIELDS ({' '.join(quoted)})]"


def parse_header_fields(data: bytes) -> list[tuple[str, bytes]]:
    """Unfold a header block into ``(lower-case name, value)`` in message order.

    A line that is no header is skipped.
    """
    values: list[tuple[str, bytearray]] = []
    current: bytearray | None = None
    for raw in data.split(b"\n"):
        line = raw.rstrip(b"\r")
        if line[:1] in (b" ", b"\t"):
            if current is not None:
                current.extend(b" " + line.strip())
            continue
        name, sep, value = line.partition(b":")
        if not sep or not name or name != name.strip():
            current = None
            continue
        current = bytearray(value.strip())
        values.append((name.decode("latin-1").lower(), current))
    return [(key, bytes(joined)) for key, joined in values]


def group_fields(fields: Iterable[tuple[str, bytes]]) -> dict[str, list[bytes]]:
    out: dict[str, list[bytes]] = {}
    for key, value in fields:
        out.setdefault(key, []).append(value)
    return out


def parse_header_block(data: bytes) -> dict[str, list[bytes]]:
    """Unfold a header block into ``name -> values``; the order across names is not kept."""
    return group_fields(parse_header_fields(data))


def fields_block(fields: dict[bytes, Any]) -> bytes | None:
    for key, value in fields.items():
        if key.upper().startswith(_FIELDS_KEY) and isinstance(value, bytes):
            return value
    return None


class PostFilter:
    def __init__(self, built: BuiltCriteria, rules: AliasRules, limits: Limits) -> None:
        self._built = built
        self._rules = rules
        self._limits = limits
        self._items: list[str] = []
        if built.alias is not None:
            self._items.append(header_item(built.alias_headers))
        if built.has_attachment:
            self._items.append("BODYSTRUCTURE")
        self._literal = LiteralItem.HEADER if built.alias is not None else None

    @property
    def active(self) -> bool:
        return bool(self._items)

    @property
    def chunk(self) -> int:
        """Candidates per evaluation; 0 when no batch fits `L-26`."""
        return batch_size(self._limits, self._literal)

    def evaluate(
        self, session: ReadOnlySession, uids: list[int], deadline: Deadline | None
    ) -> tuple[list[Verdict], list[Note]]:
        """One verdict per uid, in order; ``uids`` is at most ``chunk`` long.

        Never a "no" for a candidate that was not looked at. Every note is a cut or an unreadable
        candidate: a caller treats any note as an incomplete scan.
        """
        notes: list[Note] = []
        if self.chunk == 0:
            notes.append(Note("limit_exceeded", "L-26"))
            return [Verdict(u, False, evaluated=False) for u in uids], notes
        got = fetch_batched(session, uids, self._items, self._literal, self._limits, deadline)
        skipped = set(got.skipped)
        verdicts: list[Verdict] = []
        for uid in uids:
            if uid in skipped:
                verdicts.append(Verdict(uid, False, evaluated=False))
            elif uid in got.failed:
                notes.append(Note("unreadable", uid=uid))
                verdicts.append(Verdict(uid, False))
            elif uid not in got.data:
                verdicts.append(Verdict(uid, False))
            else:
                keep = self._keep(uid, got.data[uid], notes)
                verdicts.append(Verdict(uid, keep))
            if deadline is not None and deadline.near():
                rest = uids[len(verdicts) :]
                verdicts.extend(Verdict(u, False, evaluated=False) for u in rest)
                break
        return verdicts, notes

    def _keep(self, uid: int, fields: dict[bytes, Any], notes: list[Note]) -> bool:
        if self._built.has_attachment and not self._has_attachment(uid, fields, notes):
            return False
        pattern = self._built.alias
        if pattern is None:
            return True
        block = fields_block(fields)
        if block is None:
            notes.append(Note("unreadable", uid=uid))
            return False
        resolution = guarded_resolve_alias(parse_header_fields(block), self._rules, self._limits)
        if resolution is None:
            notes.append(Note("malformed", uid=uid))
            return False
        if resolution.truncated:
            notes.append(Note("headers_truncated", uid=uid))
        if resolution.alias is not None:
            return matches(pattern, resolution.alias.address)
        return False

    def _has_attachment(self, uid: int, fields: dict[bytes, Any], notes: list[Note]) -> bool:
        structure = fields.get(b"BODYSTRUCTURE")
        tree = parse_bodystructure(structure, self._limits)
        if not tree.usable:
            notes.append(Note("unusable_structure", uid=uid))
            return False
        if any(part.is_attachment for part in tree.parts):
            return True
        notes.extend(_cut_notes(uid, tree.notes))
        return False


def _cut_notes(uid: int, tree_notes: Any) -> list[Note]:
    """What kept a structure walk from being complete: a limit, or a part that was dropped."""
    out: list[Note] = []
    for note in tree_notes:
        if note.kind == "limit_exceeded":
            found = Note("limit_exceeded", str(note.limit) if note.limit else None, uid)
        else:
            found = Note("unusable_structure", uid=uid)
        if found not in out:
            out.append(found)
    return out
