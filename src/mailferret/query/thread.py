"""``get_thread``: the messages of one thread, by the server's THREAD or by their headers (R§3).

Both branches start from the same candidates. Message-IDs go to the server as header criteria, a
few at a time and one UID window at a time (so no response line passes `L-20`), and whatever
mentions them is a candidate. The ids are those of the anchor and then, round by round, of every
message already linked to it (its own id and each id it names), until a round finds no new id to
ask for: a reply that names only an intermediate message is reached whichever message the call
starts from. A message's own, parent and first id are asked before any other id it names, and at
most `L-37` ids are asked in all. Besides each message's own, parent, first and last id, at most
`L-37` more are kept, so junk ids neither starve the real ones nor fill memory. With
``THREAD=REFERENCES`` advertised the server then groups the candidates read (at most `L-16`);
otherwise, or if its answer is unusable, their own Message-ID, References and In-Reply-To headers
are linked here. A header search matches substrings, so in that case a
candidate that does not link to the anchor is dropped.

Everything from the server and the headers is untrusted. An id outside a strict shape is never
sent or linked; a THREAD answer is walked without recursion and used only if every number in it
is a distinct candidate; a header-derived parent is always an earlier UID, so no header makes a
loop. A cap (`L-15`, `L-16`, `L-37`), the deadline, an id left unasked or a message that could
not be read sets ``truncated``.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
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
_IDS_PER_SEARCH: Final = 3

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
    """``messages`` are in UID order, at most `L-16`; ``candidates`` counts the UIDs the searches
    named (with the anchor), not the thread's members.

    ``method`` is how they were grouped: by the server (``"thread"``) or by their ``"headers"``.
    """

    folder: OpenFolder
    uid: int
    messages: tuple[ThreadMessage, ...]
    candidates: int
    method: Literal["thread", "headers"]
    truncated: bool
    notes: tuple[Note, ...]


@dataclass(slots=True)
class _Drops:
    """What the id scan left out: an id of a bad shape or over `L-23`, header values past `L-30`,
    ids past `L-37`.

    Any of these can hide a link, so the thread is then incomplete (``truncated``).
    """

    shape: bool = False
    long: bool = False
    values: bool = False
    ids: bool = False

    def __bool__(self) -> bool:
        return self.shape or self.long or self.values or self.ids

    def note(self, notes: Notes) -> None:
        if self.shape:
            notes.add(Note("malformed"))
        if self.long:
            notes.add(Note("limit_exceeded", "L-23"))
        if self.values:
            notes.add(Note("limit_exceeded", "L-30"))
        if self.ids:
            notes.add(Note("limit_exceeded", "L-37"))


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


def _any_header(terms: list[tuple[str, str]]) -> list[Any]:
    """``OR HEADER a x OR HEADER b y HEADER c z``: flat, so no literal ends a group."""
    out: list[Any] = []
    for index, (name, value) in enumerate(terms):
        if index < len(terms) - 1:
            out.append("OR")
        out.extend(["HEADER", name, literal(value.encode("ascii"))])
    return out


def _criteria(ids: list[str]) -> tuple[Any, ...]:
    return tuple(
        _any_header([(n, i) for i in ids for n in ("Message-ID", "References", "In-Reply-To")])
    )


@dataclass(slots=True)
class _Graph:
    """Messages linked by the ids they name, built one message at a time.

    Two messages are linked when one's References or In-Reply-To names the other's Message-ID,
    or when both name the same id (as ``THREAD=REFERENCES`` does, so a thread whose root is not
    in the folder stays one thread); union-find over UIDs, so a loop links once. A parent is the
    message the In-Reply-To, or the last reference, names, and only if that arrived earlier.
    """

    limits: Limits
    drops: _Drops
    root: dict[int, int] = field(default_factory=dict)
    owner: dict[str, list[int]] = field(default_factory=dict)
    namer: dict[str, int] = field(default_factory=dict)
    parent_id: dict[int, str | None] = field(default_factory=dict)
    ids: dict[int, tuple[str, ...]] = field(default_factory=dict)
    named_ids: dict[int, tuple[str, ...]] = field(default_factory=dict)
    pool: dict[str, str] = field(default_factory=dict)
    extra: int = 0

    def find(self, uid: int) -> int:
        while self.root[uid] != uid:
            self.root[uid] = self.root[self.root[uid]]
            uid = self.root[uid]
        return uid

    def _join(self, a: int, b: int) -> None:
        self.root[self.find(a)] = self.find(b)

    def _keep(self, token: str, core: bool) -> str | None:
        """The interned ``token``, or ``None`` if it is not kept: only the ids that link a message
        (``core``) are always kept, any other only while fewer than `L-37` of those are held."""
        kept = self.pool.get(token)
        if kept is None:
            if not core:
                if self.extra >= self.limits.max_thread_ids:
                    self.drops.ids = True
                    return None
                self.extra += 1
            kept = self.pool[token] = token
        return kept

    def add(self, uid: int, block: Block) -> None:
        limits, drops = self.limits, self.drops
        own = next(
            (k for t in _ids(block.get("message-id"), limits, drops) if (k := self._keep(t, True))),
            None,
        )
        named: dict[str, None] = {}
        first: str | None = None
        last: str | None = None
        reply: str | None = None
        end: str | None = None
        for token in _ids(block.get("references"), limits, drops):
            if first is None:
                first = self._keep(token, True)
            elif kept := self._keep(token, False):
                named[kept] = None
            end = token
        if end is not None:
            last = self._keep(end, True)
        for token in _ids(block.get("in-reply-to"), limits, drops):
            if kept := self._keep(token, reply is None):
                reply = reply or kept
                named[kept] = None
        for ref in (first, last):
            if ref:
                named[ref] = None
        parent = reply or last
        self.root[uid] = uid
        self.parent_id[uid] = parent
        self.ids[uid] = tuple(dict.fromkeys(t for t in (own, parent, first) if t))
        self.named_ids[uid] = tuple(named)
        for token in named:
            self._join(uid, self.namer.setdefault(token, uid))
            for other in self.owner.get(token, ()):
                self._join(uid, other)
        if own is not None:
            if own in self.namer:
                self._join(uid, self.namer[own])
            self.owner.setdefault(own, []).append(uid)

    def frontier(self, anchor: int, emitted: set[int]) -> tuple[list[str], list[str]]:
        """The ids of the messages linked to ``anchor`` not seen before: each one's own, parent
        and first id (the ones a reply is likely to name), and every other id it names."""
        wanted = self.find(anchor)
        fresh = sorted(
            (u for u in self.root if u not in emitted and self.find(u) == wanted),
            key=lambda u: (u != anchor, u),
        )
        emitted.update(fresh)
        return (
            list(dict.fromkeys(t for u in fresh for t in self.ids[u])),
            list(dict.fromkeys(t for u in fresh for t in self.named_ids[u])),
        )

    def component(self, anchor: int) -> dict[int, int | None]:
        """The messages linked to ``anchor`` with each one's parent."""
        wanted = self.find(anchor)
        return {
            uid: min(
                (u for u in self.owner.get(self.parent_id[uid] or "", ()) if u < uid), default=None
            )
            for uid in sorted(self.root)
            if self.find(uid) == wanted
        }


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


def _search(
    session: ReadOnlySession,
    info: OpenFolder,
    ids: list[str],
    found: set[int],
    limits: Limits,
    deadline: Deadline,
    notes: Notes,
) -> bool:
    """Add the UIDs mentioning ``ids`` to ``found``, window by window; ``False`` if cut."""
    keys = _criteria(ids)
    span = window_span(limits)
    window = window_below(info.uidnext - 1, span)
    while window is not None:
        if deadline.near():
            return False
        found.update(window_uids(session, keys, None, window, _ARRIVAL, use_sort=False))
        if len(found) > limits.max_candidates:
            notes.add(Note("limit_exceeded", "L-15"))
            found.intersection_update(sorted(found)[: limits.max_candidates])
            return False
        window = window_below(window[0] - 1, span)
    return True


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


@dataclass(slots=True)
class _Found:
    """What discovery read: ``uids`` were fetched (readable or not), ``candidates`` were named."""

    uids: set[int]
    candidates: int
    truncated: bool


def _discover(
    session: ReadOnlySession,
    info: OpenFolder,
    anchor: int,
    graph: _Graph,
    fields: dict[int, dict[bytes, Any]],
    limits: Limits,
    deadline: Deadline,
    notes: Notes,
) -> _Found:
    """Ask for the ids of the messages linked to ``anchor``, read what that names, and repeat.

    It stops when no id is left to ask (complete) or at a cap or the deadline, then ``truncated``.
    Ids a message is likely to be answered by go first, across rounds, then the others; at most
    `L-37` are asked.
    Messages are read at most `L-16` in all, so a candidate over that is left unread.
    """
    found = {anchor}
    tried = {anchor}
    emitted: set[int] = set()
    searched: set[str] = set()
    core: dict[str, None] = {}
    other: dict[str, None] = {}
    truncated = False

    def read_new() -> bool:
        """Read the candidates not read yet, up to `L-16` in all; ``False`` if some are left."""
        nonlocal truncated
        new = sorted(found - tried)
        room = max(limits.max_thread_messages - len(tried), 0)
        if len(new) > room:
            notes.add(Note("limit_exceeded", "L-16"))
        tried.update(new[:room])
        more_fields, more_blocks, cut = _fetch(session, new[:room], limits, deadline, notes)
        fields.update(more_fields)
        for uid, block in more_blocks.items():
            graph.add(uid, block)
        truncated = truncated or cut
        return len(new) <= room

    while True:
        fresh_core, fresh_other = graph.frontier(anchor, emitted)
        for token in fresh_core:
            if token not in searched:
                core[token] = None
                other.pop(token, None)
        for token in fresh_other:
            if token not in searched and token not in core:
                other[token] = None
        queue = core or other
        if not queue:
            break
        room = limits.max_thread_ids - len(searched)
        if room <= 0:
            notes.add(Note("limit_exceeded", "L-37"))
            return _Found(tried, len(found), True)
        chunk = list(queue)[: min(_IDS_PER_SEARCH, room)]
        for token in chunk:
            del queue[token]
        whole = _search(session, info, chunk, found, limits, deadline, notes)
        if not read_new() or not whole:
            return _Found(tried, len(found), True)
        searched.update(chunk)
    return _Found(tried, len(found), truncated)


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
    graph = _Graph(limits, drops)
    graph.add(uid, blocks[uid])
    read = _discover(session, info, uid, graph, fields, limits, deadline, notes)
    ordered = sorted(read.uids)
    grouping = None
    if session.capabilities.thread_references and len(ordered) > 1:
        grouping = _server_thread(session, ordered, uid)
        if grouping is None:
            notes.add(Note("thread_fallback"))
    members = grouping if grouping is not None else graph.component(uid)
    drops.note(notes)
    truncated = read.truncated or bool(drops)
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
        read.candidates,
        "thread" if grouping is not None else "headers",
        truncated,
        tuple(notes.items),
    )
