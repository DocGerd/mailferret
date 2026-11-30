"""Windows, paging, bounds and the sort branch of ``search`` (A§2.6, T-08, T-14)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from mailferret.aliases import AliasRules
from mailferret.limits import Limits
from mailferret.query import (
    Deadline,
    Note,
    QueryError,
    SearchFilters,
    SearchPage,
    SearchRequest,
    search,
    window_span,
)
from mailferret.query.search import _hit
from tests.support.imap_fake import FakeImapServer
from tests.unit.query.conftest import Opener
from tests.unit.query.mailbox import ATTACHED, FakeMailbox, Msg

RULES = AliasRules.create()
ACCOUNT = "work"


def mailbox(server: FakeImapServer, uids: list[int], **kw: Any) -> FakeMailbox:
    box = FakeMailbox({u: Msg(u) for u in uids}, **kw)
    box.install(server)
    return box


def pages(
    session: Any,
    request: SearchRequest,
    limits: Limits,
    deadline: Callable[[], Deadline] | None = None,
    account: str = ACCOUNT,
) -> list[SearchPage]:
    out: list[SearchPage] = []
    while True:
        page = search(session, account, request, RULES, limits, deadline() if deadline else None)
        out.append(page)
        if page.next_cursor is None:
            return out
        assert len(out) < 200, "the cursor does not advance"
        request = SearchRequest(
            request.folder,
            request.filters,
            request.page_size,
            page.next_cursor,
            request.sort,
            request.reverse,
        )


def test_windows_keep_every_line_under_l20_and_pages_are_complete(
    server: FakeImapServer, opener: Opener
) -> None:
    """T-08: a match set larger than one window, no line over L-20, results complete."""
    limits = Limits(max_line_bytes=1000)
    uids = list(range(1, 400, 2))
    box = mailbox(server, uids)
    session = opener(server, limits)
    got = pages(session, SearchRequest("INBOX", page_size=30), limits)
    seen = [h.uid for p in got for h in p.hits]
    assert seen == sorted(uids, reverse=True)
    assert not any(p.truncated for p in got)
    assert len(box.search_lines) > 3
    assert max(box.search_lines) <= limits.max_line_bytes
    assert window_span(limits) * 11 + 16 <= limits.max_line_bytes
    assert got[-1].next_cursor is None


def test_a_search_over_nothing_is_one_empty_page(server: FakeImapServer, opener: Opener) -> None:
    mailbox(server, [])
    page = search(opener(server), ACCOUNT, SearchRequest("INBOX"), RULES)
    assert page.hits == () and page.next_cursor is None and not page.truncated


def test_a_window_too_narrow_for_one_uid_is_refused() -> None:
    with pytest.raises(QueryError) as err:
        window_span(Limits(max_line_bytes=20))
    assert (err.value.code, err.value.limit) == ("limit_exceeded", "L-20")
    assert window_span(Limits(max_line_bytes=27)) == 1


def test_the_cursor_survives_expunges_inside_its_window(
    server: FakeImapServer, opener: Opener
) -> None:
    box = mailbox(server, list(range(1, 21)))
    session = opener(server)
    first = search(session, ACCOUNT, SearchRequest("INBOX", page_size=5), RULES)
    assert [h.uid for h in first.hits] == [20, 19, 18, 17, 16]
    del box.messages[19]
    del box.messages[3]
    request = SearchRequest("INBOX", page_size=5, cursor=first.next_cursor)
    second = search(session, ACCOUNT, request, RULES)
    assert [h.uid for h in second.hits] == [15, 14, 13, 12, 11]


def test_the_candidate_ceiling_sets_truncated_and_the_cursor_resumes(
    server: FakeImapServer, opener: Opener
) -> None:
    """L-15: a scan that stops short is truncated, never "no match", and can be continued."""
    limits = Limits(max_candidates=10)
    box = mailbox(server, list(range(1, 31)))
    for uid in (3, 27):
        box.messages[uid].structure = ATTACHED
    session = opener(server, limits)
    request = SearchRequest("INBOX", SearchFilters(has_attachment=True), page_size=5)
    first = search(session, ACCOUNT, request, RULES, limits)
    assert [h.uid for h in first.hits] == [27]
    assert first.truncated and first.next_cursor is not None
    assert first.considered == 10
    got = pages(session, request, limits)
    assert sorted(h.uid for p in got for h in p.hits) == [3, 27]
    assert got[-1].next_cursor is None and not got[-1].truncated


def test_a_near_deadline_truncates_with_a_resumable_cursor(
    server: FakeImapServer, opener: Opener
) -> None:
    """L-13: the scan stops short with truncated, and the cursor continues from there."""
    limits = Limits(max_line_bytes=1000)
    mailbox(server, list(range(1, 300)))
    session = opener(server, limits)
    deadline = Deadline(100.0, clock=lambda: 0.0)
    ticks = iter([False, False, True])
    deadline.near = lambda: next(ticks, True)  # type: ignore[method-assign]
    request = SearchRequest("INBOX", SearchFilters(unseen=True), page_size=200)
    page = search(session, ACCOUNT, request, RULES, limits, deadline)
    assert page.truncated and page.next_cursor is not None
    follow = SearchRequest("INBOX", request.filters, 200, page.next_cursor)
    rest = search(session, ACCOUNT, follow, RULES, limits)
    assert not rest.truncated
    seen = [h.uid for h in page.hits] + [h.uid for h in rest.hits]
    assert 0 < len(page.hits) < 200
    assert seen == list(range(299, 299 - len(seen), -1))


def test_a_page_ending_at_the_last_match_has_no_cursor(
    server: FakeImapServer, opener: Opener
) -> None:
    mailbox(server, [1, 2, 3])
    page = search(opener(server), ACCOUNT, SearchRequest("INBOX", page_size=3), RULES)
    assert [h.uid for h in page.hits] == [3, 2, 1] and page.next_cursor is None


def test_the_sort_branch_orders_each_window(server: FakeImapServer, opener: Opener) -> None:
    box = mailbox(server, [1, 2, 3])
    request = SearchRequest("INBOX", sort="date", reverse=True)
    page = search(opener(server), ACCOUNT, request, RULES)
    assert "UID SORT (REVERSE DATE) UTF-8" in box.searches[0]
    assert [h.uid for h in page.hits] == [3, 2, 1]
    assert not page.notes


def test_without_sort_the_order_falls_back_to_uid_descending(
    server_no_sort: FakeImapServer, opener: Opener
) -> None:
    box = mailbox(server_no_sort, [1, 2, 3])
    request = SearchRequest("INBOX", sort="subject")
    page = search(opener(server_no_sort), ACCOUNT, request, RULES)
    assert "UID SEARCH" in box.searches[0] and "SORT" not in box.searches[0]
    assert [h.uid for h in page.hits] == [3, 2, 1]
    assert [n.kind for n in page.notes] == ["sort_unavailable"]


@pytest.mark.parametrize("size", [0, -1, 201])
def test_page_size_is_bounded(server: FakeImapServer, opener: Opener, size: int) -> None:
    mailbox(server, [1])
    with pytest.raises(QueryError):
        search(opener(server), ACCOUNT, SearchRequest("INBOX", page_size=size), RULES)
    assert not [c for c in server.commands if c.verb in ("UID", "EXAMINE")]


def test_an_unknown_folder_never_reaches_examine(server: FakeImapServer, opener: Opener) -> None:
    mailbox(server, [1])
    session = opener(server)
    for name in ("Nope", 'INBOX" STORE', "INBOX\r\nA9 STORE 1 +FLAGS (\\Seen)", ""):
        with pytest.raises(QueryError) as err:
            search(session, ACCOUNT, SearchRequest(name), RULES)
        assert err.value.code == "not_found"
    assert not [c for c in server.commands if c.verb == "EXAMINE"]


def test_the_wire_holds_only_read_only_commands(server: FakeImapServer, opener: Opener) -> None:
    mailbox(server, [1, 2])
    request = SearchRequest("inbox", SearchFilters(subject="x"), sort="date")
    search(opener(server), ACCOUNT, request, RULES)
    verbs = {(c.verb, c.sub) for c in server.commands}
    assert verbs <= {
        ("CAPABILITY", None),
        ("LOGIN", None),
        ("LIST", None),
        ("EXAMINE", None),
        ("UID", "SORT"),
        ("UID", "FETCH"),
        ("LOGOUT", None),
    }
    assert not any("BODY[" in c.line.replace("BODY[HEADER", "") for c in server.commands)


def test_a_sort_answered_with_only_ok_is_an_empty_window_and_the_session_lives(
    server: FakeImapServer, opener: Opener
) -> None:
    server.on(
        "EXAMINE", ["* 1 EXISTS\r\n* OK [UIDVALIDITY 7]\r\n* OK [UIDNEXT 9]\r\n{tag} OK done\r\n"]
    )
    server.on("LIST", ['* LIST () "/" "INBOX"\r\n{tag} OK done\r\n'])
    server.on("UID SORT", ["{tag} OK done\r\n"])
    session = opener(server)
    page = search(session, ACCOUNT, SearchRequest("INBOX", sort="date"), RULES)
    assert page.hits == () and page.next_cursor is None
    assert session.usable


def _envelope(subject: str, count: int = 1, name: str = "Bob") -> Any:
    from types import SimpleNamespace

    def address(i: int) -> Any:
        return SimpleNamespace(name=name, route=None, mailbox=f"u{i}", host="example.com")

    people = tuple(address(i) for i in range(count))
    return SimpleNamespace(subject=subject, from_=people, to=people, cc=people)


def _notes(subject: str, count: int = 1, limits: Limits | None = None) -> tuple[Any, list[Note]]:
    limits = limits or Limits()
    notes: list[Note] = []
    hit = _hit(7, {b"ENVELOPE": _envelope(subject, count)}, limits, notes)
    return hit, notes


def test_a_hit_with_format_controls_says_they_were_stripped() -> None:
    hit, notes = _notes("Pay‮ now​")
    assert hit.subject == "Pay now"
    assert notes == [Note("format_stripped", uid=7)]


def test_a_hit_with_a_subject_cut_at_l04_says_so() -> None:
    hit, notes = _notes("x" * 20_000)
    assert len(hit.subject) == Limits().max_header_value_chars
    assert notes == [Note("limit_exceeded", "L-04", uid=7)]


def test_a_hit_with_more_than_l31_addresses_says_so() -> None:
    hit, notes = _notes("plain", 70)
    assert len(hit.sender) == len(hit.to) == len(hit.cc) == Limits().max_header_addresses
    assert notes == [Note("limit_exceeded", "L-31", uid=7)]


def test_an_address_with_format_controls_or_a_long_name_is_noted() -> None:
    hit = _hit(7, {b"ENVELOPE": _envelope("s", 1, "Bo‮b")}, Limits(), notes := [])
    assert Note("format_stripped", uid=7) in notes and "‮" not in hit.sender[0]
    notes.clear()
    _hit(7, {b"ENVELOPE": _envelope("s", 1, "n" * 20_000)}, Limits(), notes)
    assert notes == [Note("limit_exceeded", "L-04", uid=7)]


def test_a_clean_hit_has_no_notes() -> None:
    assert _notes("Hello", 3)[1] == []


def test_the_notes_of_a_hit_reach_the_page_with_their_uid(
    server: FakeImapServer, opener: Opener
) -> None:
    box = FakeMailbox({1: Msg(1, subject="Pay‮ now")})
    box.install(server)
    page = search(opener(server), ACCOUNT, SearchRequest("INBOX"), RULES)
    assert page.hits[0].subject == "Pay now"
    assert page.notes == (Note("format_stripped", uid=1),)
