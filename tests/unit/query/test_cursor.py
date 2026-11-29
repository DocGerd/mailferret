"""The paging cursor: round trip, binding to its search, bounded on decode (A§2.6, T-14)."""

from __future__ import annotations

import base64
import json
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from mailferret.aliases import AliasRules
from mailferret.limits import MAX_CURSOR_CHARS, Limits
from mailferret.query import QueryError, SearchFilters, SearchRequest, search
from mailferret.query.cursor import Cursor, binding, decode, encode, unpack
from mailferret.query.windows import MAX_UID
from tests.support.imap_fake import FakeImapServer
from tests.unit.query.conftest import Opener
from tests.unit.query.mailbox import FakeMailbox, Msg

SPAN = 1000
BOUND = binding("work", "INBOX", 7, "order", "filters")
GOOD = Cursor(uidnext=500, lo=100, hi=199, pos=7, last=150)
RULES = AliasRules.create()


def _forge(items: list[Any]) -> str:
    body = json.dumps(items, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(body).decode().rstrip("=")


def test_a_cursor_round_trips() -> None:
    assert decode(encode(GOOD, BOUND), BOUND, SPAN) == GOOD
    assert len(encode(GOOD, BOUND)) < MAX_CURSOR_CHARS


def test_a_cursor_is_bound_to_its_search() -> None:
    text = encode(GOOD, BOUND)
    for other in (
        binding("personal", "INBOX", 7, "order", "filters"),
        binding("work", "Sent", 7, "order", "filters"),
        binding("work", "INBOX", 8, "order", "filters"),
        binding("work", "INBOX", 7, "order", "other"),
    ):
        with pytest.raises(QueryError) as err:
            decode(text, other, SPAN)
        assert err.value.code == "invalid_input"


@pytest.mark.parametrize(
    "items",
    [
        [2, BOUND, 500, 100, 199, 7, 150, 0, 9],
        [3, BOUND, 500, 100, 199, 7, 150, 0],
        [2, BOUND, 500, 0, 199, 7, 150, 0],
        [2, BOUND, 500, 100, 500, 7, 150, 0],
        [2, BOUND, 500, 199, 100, 7, 150, 0],
        [2, BOUND, 500, 100, 199, 101, 150, 0],
        [2, BOUND, 500, 100, 199, -1, 150, 0],
        [2, BOUND, 500, 100, 199, 7, 200, 0],
        [2, BOUND, 500, 100, 199, 7, MAX_UID + 1, 0],
        [2, BOUND, 500, 100, 199, 7, 0, 0],
        [2, BOUND, 500, 100, 199, 7, 99, 0],
        [2, BOUND, 500, 100, 199, 0, 150, 0],
        [2, BOUND, 500, 100, 199, True, 150, 0],
        [2, BOUND, 500, 100, 199, 7.0, 150, 0],
        [2, BOUND, "500", 100, 199, 7, 150, 0],
        [2, BOUND, 500, 100, 199, 7, 150],
        [2, BOUND, 500, 100, 199, 7, 150, -1],
        [2, BOUND, 500, 100, 199, 7, 150, 2**32],
        [2, BOUND, 500, 100, 199, 7, 150, True],
        [2, BOUND, 500, 100, 199, 7, 150, "0"],
        [2, BOUND, 500, 1, 2000, 7, 150, 0],
        {"v": 1},
        "text",
    ],
)
def test_a_forged_field_is_refused(items: Any) -> None:
    with pytest.raises(QueryError):
        decode(_forge(items), BOUND, SPAN)


def test_a_window_wider_than_the_span_is_refused() -> None:
    with pytest.raises(QueryError):
        decode(encode(GOOD, BOUND), BOUND, 50)


@pytest.mark.parametrize(
    "text", ["", "!!!", "a" * (MAX_CURSOR_CHARS + 1), "é", _forge([1]), "bnVsbA"]
)
def test_malformed_text_is_refused(text: str) -> None:
    with pytest.raises(QueryError):
        decode(text, BOUND, SPAN)


@given(st.text(max_size=400))
def test_decode_only_ever_returns_a_bounded_cursor_or_a_query_error(text: str) -> None:
    try:
        cursor = decode(text, BOUND, SPAN)
    except QueryError:
        return
    assert 1 <= cursor.lo <= cursor.hi < cursor.uidnext
    assert cursor.hi - cursor.lo < SPAN
    assert 0 <= cursor.pos <= SPAN and 0 <= cursor.last <= cursor.hi


@given(
    st.integers(2, MAX_UID),
    st.integers(1, MAX_UID),
    st.integers(0, SPAN - 1),
    st.integers(0, SPAN),
)
def test_every_valid_cursor_round_trips(uidnext: int, hi: int, width: int, pos: int) -> None:
    hi = min(hi, uidnext - 1)
    lo = max(1, hi - width)
    pos = min(pos, hi - lo + 1)
    cursor = Cursor(uidnext, lo, hi, pos, hi if pos else 0)
    assert decode(encode(cursor, BOUND), BOUND, SPAN) == cursor


def test_a_cursor_from_another_account_folder_or_search_is_refused_by_search(
    server: FakeImapServer, opener: Opener
) -> None:
    """T-14: the cursor of one account's search is no key into another's."""
    FakeMailbox({u: Msg(u) for u in range(1, 40)}, folders=("INBOX", "Other")).install(server)
    session = opener(server)
    request = SearchRequest("INBOX", page_size=5)
    page = search(session, "work", request, RULES)
    assert page.next_cursor is not None
    follow = SearchRequest("INBOX", page_size=5, cursor=page.next_cursor)
    assert search(session, "work", follow, RULES).hits
    refused = [
        ("personal", follow),
        ("work", SearchRequest("Other", page_size=5, cursor=page.next_cursor)),
        ("work", SearchRequest("INBOX", SearchFilters(unseen=True), 5, page.next_cursor)),
        ("work", SearchRequest("INBOX", page_size=5, cursor=page.next_cursor, sort="size")),
    ]
    for account, req in refused:
        before = len(server.commands)
        with pytest.raises(QueryError) as err:
            search(session, account, req, RULES)
        assert err.value.code == "invalid_input"
        assert not [c for c in server.commands[before:] if c.sub in ("SEARCH", "SORT")]


def test_a_cursor_over_a_narrower_window_than_the_limits_allow_is_refused(
    server: FakeImapServer, opener: Opener
) -> None:
    FakeMailbox({u: Msg(u) for u in range(1, 300)}).install(server)
    wide = Limits()
    page = search(opener(server), "work", SearchRequest("INBOX", page_size=5), RULES, wide)
    assert page.next_cursor is not None
    narrow = Limits(max_line_bytes=1000)
    with pytest.raises(QueryError):
        search(
            opener(server, narrow),
            "work",
            SearchRequest("INBOX", page_size=5, cursor=page.next_cursor),
            RULES,
            narrow,
        )


def test_a_malformed_cursor_costs_no_command(server: FakeImapServer, opener: Opener) -> None:
    """T-14: the cursor's size and shape are checked before LIST and EXAMINE."""
    FakeMailbox({u: Msg(u) for u in range(1, 40)}).install(server)
    session = opener(server)
    forged = [
        "a" * (MAX_CURSOR_CHARS + 1),
        "!!!",
        _forge([2, BOUND, 500, 100, 199, 7, 200, 0]),
        _forge([2, 7, 500, 100, 199, 7, 150, 0]),
    ]
    for text in forged:
        before = len(server.commands)
        with pytest.raises(QueryError) as err:
            search(session, "work", SearchRequest("INBOX", cursor=text), RULES)
        assert err.value.code == "invalid_input"
        assert len(server.commands) == before


def test_a_cursor_does_not_survive_a_uidvalidity_change(
    server: FakeImapServer, opener: Opener
) -> None:
    """T-14: UIDs of another UIDVALIDITY epoch name other messages."""
    box = FakeMailbox({u: Msg(u) for u in range(1, 40)})
    box.install(server)
    session = opener(server)
    page = search(session, "work", SearchRequest("INBOX", page_size=5), RULES)
    assert page.next_cursor is not None
    box.uidvalidity += 1
    before = len(server.commands)
    with pytest.raises(QueryError) as err:
        search(session, "work", SearchRequest("INBOX", page_size=5, cursor=page.next_cursor), RULES)
    assert err.value.code == "invalid_input"
    assert not [c for c in server.commands[before:] if c.sub in ("SEARCH", "SORT", "FETCH")]


def _padded(size: int) -> str:
    """A well-formed cursor whose JSON is padded with whitespace to ``size`` bytes."""
    body = encode(GOOD, BOUND)
    raw = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))
    return base64.urlsafe_b64encode(raw + b" " * (size - len(raw))).decode().rstrip("=")


AT_CAP = MAX_CURSOR_CHARS * 3 // 4
OVER_CAP = AT_CAP + 1


def test_the_cursor_cap_is_what_refuses_a_well_formed_cursor() -> None:
    """T-14: a cursor valid in every other way is refused only for its length."""
    assert len(_padded(AT_CAP)) == MAX_CURSOR_CHARS
    assert len(_padded(OVER_CAP)) > MAX_CURSOR_CHARS
    assert decode(_padded(AT_CAP), BOUND, SPAN) == GOOD
    with pytest.raises(QueryError) as err:
        decode(_padded(OVER_CAP), BOUND, SPAN)
    assert err.value.code == "invalid_input"
    with pytest.raises(QueryError):
        unpack(_padded(OVER_CAP), SPAN)


def test_a_padded_cursor_over_the_cap_costs_no_command(
    server: FakeImapServer, opener: Opener
) -> None:
    FakeMailbox({u: Msg(u) for u in range(1, 40)}).install(server)
    session = opener(server)
    before = len(server.commands)
    with pytest.raises(QueryError) as err:
        search(session, "work", SearchRequest("INBOX", cursor=_padded(OVER_CAP)), RULES)
    assert err.value.code == "invalid_input"
    assert len(server.commands) == before
