"""Paging over an order the server may break differently on every call (A§2.6, T-14).

RFC 5256 breaks ties by sequence number, but a server need not: ties may fall differently on
each SORT, and resuming by position would then drop or repeat candidates without a trace.
"""

from __future__ import annotations

from collections.abc import Sequence

import pytest

from mailferret.aliases import AliasRules
from mailferret.query import QueryError, SearchRequest, search
from tests.support.imap_fake import Command, FakeImapServer, Part
from tests.unit.query.conftest import Opener
from tests.unit.query.mailbox import FakeMailbox, Msg

RULES = AliasRules.create()
COUNT = 30
STABLE = list(range(COUNT, 0, -1))
TIES_SHIFTED = [30, 29, 28, 27, 25, 26, *range(24, 0, -1)]


def _server(server: FakeImapServer, orders: Sequence[list[int]]) -> FakeMailbox:
    """SORT answers ``orders[n]`` the n-th time (the last one after that)."""
    calls: list[int] = []

    def sort(cmd: Command) -> list[Part]:
        order = orders[min(len(calls), len(orders) - 1)]
        calls.append(1)
        return [f"* SORT {' '.join(map(str, order))}\r\n", "{tag} OK done\r\n"]

    server.on("UID SORT", sort)
    box = FakeMailbox({u: Msg(u) for u in range(1, COUNT + 1)})
    box.install(server)
    return box


def _first_page(session: object, **kw: object) -> tuple[list[int], str]:
    request = SearchRequest("INBOX", page_size=5, sort="subject", **kw)  # type: ignore[arg-type]
    page = search(session, "work", request, RULES)  # type: ignore[arg-type]
    assert page.next_cursor is not None
    return [h.uid for h in page.hits], page.next_cursor


def _next(session: object, cursor: str) -> list[int]:
    request = SearchRequest("INBOX", page_size=5, sort="subject", cursor=cursor)
    return [h.uid for h in search(session, "work", request, RULES).hits]  # type: ignore[arg-type]


def test_a_sort_order_that_shifts_between_pages_is_refused_not_silently_short(
    server: FakeImapServer, opener: Opener
) -> None:
    _server(server, [STABLE, TIES_SHIFTED])
    session = opener(server)
    first, cursor = _first_page(session)
    assert first == [30, 29, 28, 27, 26]
    with pytest.raises(QueryError) as err:
        _next(session, cursor)
    assert err.value.code == "invalid_input"


def test_a_stable_sort_order_pages_on_and_survives_an_expunge_after_the_position(
    server: FakeImapServer, opener: Opener
) -> None:
    box = _server(server, [STABLE])
    session = opener(server)
    _, cursor = _first_page(session)
    del box.messages[3]
    assert _next(session, cursor) == [25, 24, 23, 22, 21]


def test_an_expunge_before_the_position_in_a_sorted_listing_is_refused(
    server: FakeImapServer, opener: Opener
) -> None:
    """The sorted prefix cannot be told from a reordered one once it has lost a member."""
    _server(server, [STABLE, [u for u in STABLE if u != 29]])
    session = opener(server)
    _, cursor = _first_page(session)
    with pytest.raises(QueryError) as err:
        _next(session, cursor)
    assert err.value.code == "invalid_input"


def test_the_default_order_is_by_uid_whatever_the_servers_ties(
    server: FakeImapServer, opener: Opener
) -> None:
    _server(server, [TIES_SHIFTED, STABLE, TIES_SHIFTED])
    session = opener(server)
    request = SearchRequest("INBOX", page_size=7)
    seen: list[int] = []
    for _ in range(10):
        page = search(session, "work", request, RULES)
        seen += [h.uid for h in page.hits]
        if page.next_cursor is None:
            break
        request = SearchRequest("INBOX", page_size=7, cursor=page.next_cursor)
    assert seen == STABLE
    assert not [c for c in server.commands if c.sub == "SORT"]
