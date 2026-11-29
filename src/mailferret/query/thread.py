"""``get_thread``: the messages of one thread, by the server's THREAD or by their headers (R§3).

Both branches start from the same candidates. The anchor's own, root and parent Message-IDs go to
the server as header criteria, one UID window at a time (so no response line passes `L-20`), and
whatever mentions them is a candidate. With ``THREAD=REFERENCES`` advertised the server then
groups at most `L-16` candidates; otherwise, or if its answer is unusable, the candidates' own
Message-ID, References and In-Reply-To headers are linked here. A header search matches
substrings, so in that case a candidate that does not link to the anchor is dropped.

Everything from the server and the headers is untrusted. An id outside a strict shape is never
sent or linked; a THREAD answer is walked without recursion and used only if every number in it
is a distinct candidate; a header-derived parent is always an earlier UID, so no header makes a
loop. A cap (`L-15`, `L-16`), the deadline or a message that could not be read sets ``truncated``.
"""

from __future__ import annotations

import re
from collections.abc import Container, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Final, Literal

from imapclient.imapclient import literal  # type: ignore[import-untyped]

from mailferret.imap import CommandRejected, LiteralItem, ReadOnlySession, ServerError
from mailferret.limits import Limits
from mailferret.query.deadline import Deadline
from mailferret.query.errors import Note, QueryError
from mailferret.query.fetch import FetchResult, batch_size, fetch_batched
from mailferret.query.folders import OpenFolder, open_message_folder
from mailferret.query.message_text import Notes, header_addresses, header_flags, header_text
from mailferret.query.postfilter import fields_block, header_item, parse_header_block
from mailferret.query.scan import Order, window_uids
from mailferret.query.windows import window_below, window_span

THREAD_HEADERS: Final = (
    "Subject",
    "From",
    "To",
    "Cc",
    "Date",
    "Message-ID",
    "References",
    "In-Reply-To",
)
ITEMS: Final = ["FLAGS", "INTERNALDATE", "RFC822.SIZE", header_item(THREAD_HEADERS)]
_TOKEN: Final = re.compile(r"<[^<>]*>")
_SHAPE: Final = re.compile(r"<[A-Za-z0-9!#$%&'*+/=?^_`|~.@:\[\]-]+>")
_ARRIVAL: Final = Order("arrival", True)

Block = dict[str, list[bytes]]


@dataclass(frozen=True, slots=True)
class ThreadMessage:
    """One message of a thread; text fields are mail-derived (untrusted).

    ``parent_uid`` is the message it answers, if that one is in the result. ``readable`` is
    false if the headers could not be fetched; only ``uid`` is then set.
    """

    uid: int
    readable: bool = True
    parent_uid: int | None = None
    flags: tuple[str, ...] = ()
    internal_date: datetime | None = None
    size: int | None = None
    subject: str | None = None
    sender: tuple[str, ...] = ()
    to: tuple[str, ...] = ()
    cc: tuple[str, ...] = ()
    date: str | None = None
    message_id: str | None = None


@dataclass(frozen=True, slots=True)
class ThreadResult:
    """``messages`` are in UID order, at most `L-16`; ``total`` counts the candidates found.

    ``method`` is how they were grouped: by the server (``"thread"``) or by their ``"headers"``.
    """

    folder: OpenFolder
    uid: int
    messages: tuple[ThreadMessage, ...]
    total: int
    method: Literal["thread", "headers"]
    truncated: bool
    notes: tuple[Note, ...]


@dataclass(slots=True)
class _Drops:
    """What the id scan left out: an id of a bad shape or over `L-23`, header values past `L-30`.

    Any of these can hide a link, so the thread is then incomplete (``truncated``).
    """

    shape: bool = False
    long: bool = False
    values: bool = False

    def __bool__(self) -> bool:
        return self.shape or self.long or self.values

    def note(self, notes: Notes) -> None:
        if self.shape:
            notes.add(Note("malformed"))
        if self.long:
            notes.add(Note("limit_exceeded", "L-23"))
        if self.values:
            notes.add(Note("limit_exceeded", "L-30"))


@dataclass(slots=True)
class _Refs:
    """What one message says about others. ``linked`` holds only ids a caller asked for."""

    first: str | None = None
    last: str | None = None
    reply_to: str | None = None
    linked: set[str] = field(default_factory=set)

    @property
    def parent(self) -> str | None:
        return self.reply_to or self.last


def _ids(values: list[bytes] | None, limits: Limits, drops: _Drops) -> Iterator[str]:
    """Each acceptable ``<...>`` of the values, lower-cased; any other is recorded in ``drops``."""
    wanted = values or []
    if len(wanted) > limits.max_header_values:
        drops.values = True
    for value in wanted[: limits.max_header_values]:
        text = value[: limits.max_header_bytes].decode("latin-1")
        for found in _TOKEN.finditer(text):
            token = found.group()
            if len(token) > limits.max_query_chars:
                drops.long = True
            elif not _SHAPE.fullmatch(token):
                drops.shape = True
            else:
                yield token.lower()


def _own_id(block: Block, limits: Limits, drops: _Drops) -> str | None:
    return next(_ids(block.get("message-id"), limits, drops), None)


def _refs(block: Block, limits: Limits, drops: _Drops, known: Container[str] = ()) -> _Refs:
    out = _Refs()
    for token in _ids(block.get("references"), limits, drops):
        out.first = out.first or token
        out.last = token
        if token in known:
            out.linked.add(token)
    for token in _ids(block.get("in-reply-to"), limits, drops):
        out.reply_to = out.reply_to or token
        if token in known:
            out.linked.add(token)
    return out


def _any_header(terms: list[tuple[str, str]]) -> list[Any]:
    """``OR HEADER a x OR HEADER b y HEADER c z``: flat, so no literal ends a group."""
    out: list[Any] = []
    for index, (name, value) in enumerate(terms):
        if index < len(terms) - 1:
            out.append("OR")
        out.extend(["HEADER", name, literal(value.encode("ascii"))])
    return out


def _criteria(own: str | None, refs: _Refs) -> tuple[Any, ...]:
    wanted = dict.fromkeys(i for i in (own, refs.first, refs.parent) if i)
    return tuple(
        _any_header([(n, i) for i in wanted for n in ("Message-ID", "References", "In-Reply-To")])
    )


def flatten(raw: object, allowed: set[int], anchor: int) -> dict[int, int | None] | None:
    """The thread of ``anchor`` in a THREAD answer as ``uid -> parent``, or ``None``.

    The walk keeps its own stack, so a deeply nested answer cannot exhaust the interpreter's, and
    it opens at most twice as many lists as there are candidates (a list holds a number or a
    nested list, never nothing). A number that is not a candidate, a repeat, or any other type
    makes the whole answer unusable.
    """
    if not isinstance(raw, tuple | list):
        return None
    seen: set[int] = set()
    budget = 2 * len(allowed)
    found: dict[int, int | None] | None = None
    for thread in raw:
        if not isinstance(thread, tuple | list):
            return None
        parents: dict[int, int | None] = {}
        stack: list[tuple[Iterator[Any], int | None]] = [(iter(thread), None)]
        budget -= 1
        while stack and budget >= 0:
            nodes, parent = stack[-1]
            for item in nodes:
                if type(item) is int:
                    if item not in allowed or item in seen:
                        return None
                    seen.add(item)
                    parents[item] = parent
                    parent = item
                    stack[-1] = (nodes, parent)
                elif isinstance(item, tuple | list):
                    stack.append((iter(item), parent))
                    budget -= 1
                    break
                else:
                    return None
            else:
                stack.pop()
        if budget < 0:
            return None
        if anchor in parents:
            found = parents
    return found


def _candidates(
    session: ReadOnlySession,
    info: OpenFolder,
    keys: tuple[Any, ...],
    limits: Limits,
    deadline: Deadline,
    notes: Notes,
) -> tuple[set[int], bool]:
    """UIDs of messages mentioning ``keys``, window by window; ``True`` if the scan was cut."""
    found: set[int] = set()
    span = window_span(limits)
    window = window_below(info.uidnext - 1, span)
    while window is not None:
        if deadline.near():
            return found, True
        found.update(window_uids(session, keys, None, window, _ARRIVAL, use_sort=False))
        if len(found) > limits.max_candidates:
            notes.add(Note("limit_exceeded", "L-15"))
            return set(sorted(found)[: limits.max_candidates]), True
        window = window_below(window[0] - 1, span)
    return found, False


def _server_thread(
    session: ReadOnlySession, uids: list[int], anchor: int
) -> dict[int, int | None] | None:
    """The server's grouping of ``uids`` around ``anchor``, or ``None`` if it cannot be used."""
    try:
        raw = session.thread("REFERENCES", ["UID", ",".join(map(str, uids))], "UTF-8")
    except CommandRejected:
        return None
    except ServerError as exc:
        if not exc.session_usable:
            raise
        return None
    return flatten(raw, set(uids), anchor)


def _component(
    blocks: dict[int, Block], anchor: int, limits: Limits, drops: _Drops
) -> dict[int, int | None]:
    """The messages linked to ``anchor`` through ids, with each one's parent.

    Messages are linked when one's References or In-Reply-To names the other's Message-ID
    (union-find over UIDs, so a loop links once). A parent is the message the last reference, or
    In-Reply-To, names, and only if that arrived earlier.
    """
    owner: dict[str, list[int]] = {}
    for uid in sorted(blocks):
        token = _own_id(blocks[uid], limits, drops)
        if token is not None:
            owner.setdefault(token, []).append(uid)
    root = {uid: uid for uid in blocks}

    def find(uid: int) -> int:
        while root[uid] != uid:
            root[uid] = root[root[uid]]
            uid = root[uid]
        return uid

    parents: dict[int, int | None] = {}
    for uid, block in blocks.items():
        refs = _refs(block, limits, drops, owner)
        for token in refs.linked:
            for other in owner[token]:
                root[find(uid)] = find(other)
        parents[uid] = next((u for u in owner.get(refs.parent or "", ()) if u < uid), None)
    wanted = find(anchor)
    return {uid: parents[uid] for uid in blocks if find(uid) == wanted}


def _message(
    uid: int, fields: dict[bytes, Any], parent: int | None, limits: Limits, notes: Notes
) -> ThreadMessage:
    block = parse_header_block(fields_block(fields) or b"")
    size = fields.get(b"RFC822.SIZE")
    internal = fields.get(b"INTERNALDATE")
    return ThreadMessage(
        uid,
        True,
        parent,
        header_flags(fields.get(b"FLAGS"), limits, notes),
        internal if isinstance(internal, datetime) else None,
        size if type(size) is int and size >= 0 else None,
        header_text(block.get("subject"), limits, notes),
        header_addresses(block.get("from"), limits, notes),
        header_addresses(block.get("to"), limits, notes),
        header_addresses(block.get("cc"), limits, notes),
        header_text(block.get("date"), limits, notes),
        header_text(block.get("message-id"), limits, notes),
    )


def _fetch(
    session: ReadOnlySession,
    uids: list[int],
    limits: Limits,
    deadline: Deadline,
    notes: Notes,
) -> tuple[dict[int, dict[bytes, Any]], dict[int, Block], bool]:
    """Header fields of ``uids``; messages that could not be read are noted and left out."""
    got: FetchResult = fetch_batched(session, uids, ITEMS, LiteralItem.HEADER, limits, deadline)
    fields: dict[int, dict[bytes, Any]] = {}
    blocks: dict[int, Block] = {}
    cut = bool(got.skipped)
    for uid in uids:
        block = fields_block(got.data[uid]) if uid in got.data else None
        if block is None:
            if uid not in got.skipped:
                notes.add(Note("unreadable", uid=uid))
            cut = True
            continue
        fields[uid] = got.data[uid]
        blocks[uid] = parse_header_block(block)
    return fields, blocks, cut


def _anchor(
    session: ReadOnlySession, uid: int, limits: Limits
) -> tuple[dict[int, dict[bytes, Any]], dict[int, Block]]:
    """The anchor's header fields. It is asked for outside the deadline, as ``get_message`` does."""
    got = fetch_batched(session, [uid], ITEMS, LiteralItem.HEADER, limits)
    if got.skipped:
        raise QueryError("limit_exceeded", "L-26")
    if uid in got.failed:
        raise QueryError("server_error")
    fields = got.data.get(uid)
    if fields is None:
        raise QueryError("not_found")
    block = fields_block(fields)
    if block is None:
        raise QueryError("server_error")
    return {uid: fields}, {uid: parse_header_block(block)}


def get_thread(
    session: ReadOnlySession,
    folder: str,
    uid: int,
    uidvalidity: int,
    limits: Limits | None = None,
    deadline: Deadline | None = None,
) -> ThreadResult:
    """The thread of message ``uid``: at most `L-16` messages, read-only (EXAMINE, SEARCH,
    THREAD, FETCH PEEK). A missing message is ``not_found``."""
    limits = limits or Limits()
    deadline = deadline or Deadline.from_limits(limits)
    info = open_message_folder(session, folder, uid, uidvalidity, limits)
    if batch_size(limits, LiteralItem.HEADER) == 0:
        raise QueryError("limit_exceeded", "L-26")
    notes = Notes()
    fields, blocks = _anchor(session, uid, limits)
    drops = _Drops()
    own = _own_id(blocks[uid], limits, drops)
    keys = _criteria(own, _refs(blocks[uid], limits, drops))
    truncated = False
    candidates = {uid}
    if keys:
        found, truncated = _candidates(session, info, keys, limits, deadline, notes)
        candidates |= found
    ordered = sorted(candidates)
    total = len(ordered)
    if total > limits.max_thread_messages:
        notes.add(Note("limit_exceeded", "L-16"))
        truncated = True
        rest = [u for u in ordered if u != uid][: limits.max_thread_messages - 1]
        ordered = sorted([uid, *rest])
    grouping = None
    if session.capabilities.thread_references and len(ordered) > 1:
        grouping = _server_thread(session, ordered, uid)
        if grouping is None:
            notes.add(Note("thread_fallback"))
    others = [u for u in ordered if u != uid]
    more_fields, more_blocks, cut = _fetch(session, others, limits, deadline, notes)
    fields.update(more_fields)
    blocks.update(more_blocks)
    members = grouping if grouping is not None else _component(blocks, uid, limits, drops)
    drops.note(notes)
    truncated = truncated or cut or bool(drops)
    messages = tuple(
        _message(u, fields[u], members[u], limits, notes)
        if u in fields
        else ThreadMessage(u, False)
        for u in sorted(members)
    )
    return ThreadResult(
        info,
        uid,
        messages,
        total,
        "thread" if grouping is not None else "headers",
        truncated,
        tuple(notes.items),
    )
