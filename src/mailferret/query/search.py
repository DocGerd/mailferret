"""``search``: windowed candidates, post-filters and a paging cursor (A§2.6, T-08, T-09, T-14).

The candidate set is the server-side SEARCH (or SORT), run one UID window at a time, newest
window first, so no response line passes `L-20`. A page is the first ``page_size`` candidates
that pass the post-filters. The scan stops at the `L-15` candidate ceiling or when `L-13` is
near: ``truncated`` is then set and the cursor resumes where it stopped, so an incomplete scan
is never reported as "no match".
"""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass, field
from datetime import datetime
from operator import neg
from typing import Any, Final

from mailferret.aliases import AliasRules
from mailferret.content.headers import decode_header_value, format_address
from mailferret.imap import ReadOnlySession
from mailferret.limits import Limits
from mailferret.query import cursor as cursors
from mailferret.query.criteria import BuiltCriteria, SearchFilters, build_criteria
from mailferret.query.deadline import Deadline
from mailferret.query.errors import Note, QueryError
from mailferret.query.fetch import batch_size, fetch_batched
from mailferret.query.folders import OpenFolder, open_folder, resolve_folder
from mailferret.query.postfilter import PostFilter, Verdict
from mailferret.query.scan import Order, SortKey, window_uids
from mailferret.query.windows import window_below, window_span

SUMMARY_ITEMS: Final = ["FLAGS", "INTERNALDATE", "RFC822.SIZE", "ENVELOPE"]


@dataclass(frozen=True, slots=True)
class SearchRequest:
    folder: str
    filters: SearchFilters = field(default_factory=SearchFilters)
    page_size: int | None = None
    cursor: str | None = None
    sort: SortKey = "arrival"
    reverse: bool = True


@dataclass(frozen=True, slots=True)
class Hit:
    """One result; text fields are mail-derived (untrusted). ``readable`` is false if the
    summary could not be fetched or parsed, and only ``uid`` is then set."""

    uid: int
    readable: bool = False
    flags: tuple[str, ...] = ()
    internal_date: datetime | None = None
    size: int | None = None
    subject: str | None = None
    sender: tuple[str, ...] = ()
    to: tuple[str, ...] = ()
    cc: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class SearchPage:
    folder: OpenFolder
    hits: tuple[Hit, ...]
    next_cursor: str | None
    truncated: bool
    notes: tuple[Note, ...]
    considered: int


@dataclass(slots=True)
class _Stop:
    window: tuple[int, int]
    pos: int
    last: int
    seen: int = 0


def _after(uids: list[int], last: int, ascending: bool) -> int:
    """Index of the first UID past ``last`` in the window's direction; UID order is total."""
    if ascending:
        return bisect_right(uids, last)
    return bisect_right(uids, -last, key=neg)


def server_sorted(session: ReadOnlySession, order: Order) -> bool:
    """Whether the window's order comes from a SORT; arrival is UID order and needs none."""
    return session.capabilities.sort and not order.by_uid


class _Scan:
    def __init__(
        self,
        session: ReadOnlySession,
        info: OpenFolder,
        built: BuiltCriteria,
        post: PostFilter,
        order: Order,
        page_size: int,
        limits: Limits,
        deadline: Deadline,
    ) -> None:
        self.session = session
        self.info = info
        self.built = built
        self.post = post
        self.order = order
        self.page_size = page_size
        self.limits = limits
        self.deadline = deadline
        self.use_sort = server_sorted(session, order)
        self.results: list[int] = []
        self.notes: list[Note] = []
        self.considered = 0
        self.truncated = False
        self.stop: _Stop | None = None  # where the next call resumes, if anything is left

    def _uids(self, window: tuple[int, int]) -> list[int]:
        return window_uids(
            self.session, self.built.keys, self.built.charset, window, self.order,
            use_sort=self.use_sort,
        )  # fmt: skip

    def run(self, uidnext: int, start: cursors.Cursor | None) -> None:
        span = window_span(self.limits)
        if start is None:
            window = window_below(uidnext - 1, span)
            pos = last = seen = 0
        else:
            window, pos, last = (start.lo, start.hi), start.pos, start.last
            seen = start.seen
        first = start is not None
        while window is not None:
            if self.deadline.near():
                self.truncated = True
                self.stop = _Stop(window, pos, last, seen)
                return
            uids = self._uids(window)
            index = self._resume(uids, pos, last, seen) if first else 0
            first = False
            pos = last = seen = 0
            outcome = self._consume(window, uids, index)
            if outcome is not None:
                full = not self.truncated
                self.stop = self._peek(outcome, uids, span) if full else outcome
                return
            window = window_below(window[0] - 1, span)

    def _resume(self, uids: list[int], pos: int, last: int, seen: int) -> int:
        """Where a cursor's position falls in a window searched again.

        UID order is total, so it resumes by ``last``, never by position: an expunged or no longer
        matching ``last`` loses nothing. In a server's sort order ties may fall differently on each
        call, which would drop or repeat candidates silently: the candidates before the position
        must be the ones already taken.
        """
        if pos == 0:
            return 0
        if not self.use_sort:
            return _after(uids, last, self.order.ascending)
        if cursors.digest(uids[:pos]) != seen:
            raise QueryError("invalid_input", detail="cursor no longer matches the mailbox")
        return pos

    def _stop(self, window: tuple[int, int], uids: list[int], index: int) -> _Stop:
        last = uids[index - 1] if index else 0
        seen = cursors.digest(uids[:index]) if self.use_sort and index else 0
        return _Stop(window, index, last, seen)

    def _consume(self, window: tuple[int, int], uids: list[int], index: int) -> _Stop | None:
        """Take candidates from ``uids`` from ``index``; a ``_Stop`` if the call ends here."""
        while index < len(uids):
            if len(self.results) >= self.page_size:
                return self._stop(window, uids, index)
            room = self.limits.max_candidates - self.considered
            if room <= 0 or self.deadline.near():
                self.truncated = True
                return self._stop(window, uids, index)
            if self.post.active:
                batch = uids[index : index + max(1, min(self.post.chunk, room))]
                verdicts, notes = self.post.evaluate(self.session, batch, self.deadline)
                self.notes.extend(notes)
                self.truncated = self.truncated or bool(notes)
            else:
                take = min(self.page_size - len(self.results), room)
                verdicts = [Verdict(u, True) for u in uids[index : index + take]]
            for verdict in verdicts:
                if not verdict.evaluated:
                    self.truncated = True
                    return self._stop(window, uids, index)
                index += 1
                self.considered += 1
                if verdict.keep:
                    self.results.append(verdict.uid)
                    if len(self.results) >= self.page_size:
                        break
        if len(self.results) >= self.page_size:
            return self._stop(window, uids, index)
        return None

    def _peek(self, stop: _Stop, uids: list[int], span: int) -> _Stop | None:
        """After a full page: where the next call starts, or ``None`` if nothing is left.

        Later windows are searched until one has a candidate, so a finished search does not
        hand out a cursor that leads to an empty page.
        """
        if stop.pos < len(uids):
            return stop
        window = window_below(stop.window[0] - 1, span)
        while window is not None:
            if self.deadline.near() or self.considered >= self.limits.max_candidates:
                return _Stop(window, 0, 0)
            if self._uids(window):
                return _Stop(window, 0, 0)
            window = window_below(window[0] - 1, span)
        return None


def _page_size(request: SearchRequest, limits: Limits) -> int:
    size = request.page_size if request.page_size is not None else limits.default_page_size
    if type(size) is not int or size < 1:
        raise QueryError("invalid_input", detail="page_size")
    if size > limits.max_page_size:
        raise QueryError("limit_exceeded", "L-15")
    return size


def search(
    session: ReadOnlySession,
    account: str,
    request: SearchRequest,
    rules: AliasRules,
    limits: Limits | None = None,
    deadline: Deadline | None = None,
) -> SearchPage:
    """One page of ``request`` in its folder; read-only (EXAMINE, SEARCH/SORT, FETCH PEEK).

    ``account`` only binds the cursor. Input bounds (`L-15`, `L-23`, `L-24`, `L-26`, the cursor's
    size and shape) are checked before the first command; its binding, once the folder is open.
    """
    limits = limits or Limits()
    deadline = deadline or Deadline.from_limits(limits)
    page_size = _page_size(request, limits)
    built = build_criteria(request.filters, rules, limits)
    post = PostFilter(built, rules, limits)
    if batch_size(limits, None) == 0 or (post.active and post.chunk == 0):
        raise QueryError("limit_exceeded", "L-26")
    span = window_span(limits)
    order = Order(request.sort, request.reverse)
    unpacked = cursors.unpack(request.cursor, span) if request.cursor is not None else None
    folder = resolve_folder(session, request.folder, limits)
    info = open_folder(session, folder, limits)
    bound = cursors.binding(
        account, info.name, info.uidvalidity, order, request.filters, server_sorted(session, order)
    )
    start = cursors.claim(unpacked, bound) if unpacked is not None else None
    scan = _Scan(session, info, built, post, order, page_size, limits, deadline)
    if not session.capabilities.sort and not order.by_uid:
        scan.notes.append(Note("sort_unavailable"))
    uidnext = start.uidnext if start else info.uidnext
    scan.run(uidnext, start)
    hits, notes = _summaries(session, scan.results, limits, deadline)
    next_cursor = None
    if scan.stop is not None:
        stop = scan.stop
        position = cursors.Cursor(
            uidnext, stop.window[0], stop.window[1], stop.pos, stop.last, stop.seen
        )
        next_cursor = cursors.encode(position, bound)
    return SearchPage(
        info, hits, next_cursor, scan.truncated, (*scan.notes, *notes), scan.considered
    )


def _flags(raw: object) -> tuple[str, ...]:
    if not isinstance(raw, tuple | list):
        return ()
    return tuple(f.decode("ascii", "replace") if isinstance(f, bytes) else str(f) for f in raw)


def _names(addresses: object, limits: Limits, uid: int, notes: list[Note]) -> tuple[str, ...]:
    """Display forms of up to `L-31` addresses; a cut or a removed format character is noted."""
    if not isinstance(addresses, tuple | list):
        return ()
    shown: list[str] = []
    for address in addresses:
        formatted = format_address(address, limits)
        if formatted is None:
            continue
        if len(shown) >= limits.max_header_addresses:
            _note(notes, Note("limit_exceeded", "L-31", uid=uid))
            break
        shown.append(formatted.display)
        _mark(notes, uid, formatted.truncated, formatted.stripped)
    return tuple(shown)


def _note(notes: list[Note], note: Note) -> None:
    if note not in notes:
        notes.append(note)


def _mark(notes: list[Note], uid: int, truncated: bool, stripped: bool) -> None:
    if truncated:
        _note(notes, Note("limit_exceeded", "L-04", uid=uid))
    if stripped:
        _note(notes, Note("format_stripped", uid=uid))


def _hit(uid: int, fields: dict[bytes, Any], limits: Limits, notes: list[Note]) -> Hit:
    envelope = fields.get(b"ENVELOPE")
    raw = getattr(envelope, "subject", None)
    internal = fields.get(b"INTERNALDATE")
    size = fields.get(b"RFC822.SIZE")
    subject = None
    if raw is not None:
        decoded = decode_header_value(raw, limits)
        subject = decoded.text
        _mark(notes, uid, decoded.truncated, decoded.stripped)
    return Hit(
        uid,
        True,
        _flags(fields.get(b"FLAGS")),
        internal if isinstance(internal, datetime) else None,
        size if type(size) is int and size >= 0 else None,
        subject,
        _names(getattr(envelope, "from_", None), limits, uid, notes),
        _names(getattr(envelope, "to", None), limits, uid, notes),
        _names(getattr(envelope, "cc", None), limits, uid, notes),
    )


def _summaries(
    session: ReadOnlySession, uids: list[int], limits: Limits, deadline: Deadline
) -> tuple[tuple[Hit, ...], list[Note]]:
    got = fetch_batched(session, uids, SUMMARY_ITEMS, None, limits, deadline)
    hits: list[Hit] = []
    notes: list[Note] = []
    for uid in uids:
        fields = got.data.get(uid)
        if fields is None:
            notes.append(Note("unreadable", uid=uid))
            hits.append(Hit(uid))
            continue
        found: list[Note] = []
        try:
            hits.append(_hit(uid, fields, limits, found))
        except (TypeError, ValueError, AttributeError):
            notes.append(Note("unreadable", uid=uid))
            hits.append(Hit(uid))
            continue
        notes.extend(found)
    return tuple(hits), notes
