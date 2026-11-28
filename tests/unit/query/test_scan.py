"""A SEARCH or SORT answer is untrusted: only plain, in-window, unrepeated UIDs count (T-08)."""

from __future__ import annotations

import pytest

from mailferret.aliases import AliasRules
from mailferret.query import SearchRequest, search
from mailferret.query.scan import Order, window_uids
from tests.support.imap_fake import FakeImapServer
from tests.unit.query.conftest import Opener
from tests.unit.query.mailbox import FakeMailbox, Msg

RULES = AliasRules.create()
# 0, a negative, a repeat, above the window and above the UID range, among the valid 3, 5, 7.
HOSTILE = "5 0 5 -3 99 4294967296 18446744073709551616 7 3 3 8589934592"


def _box(server: FakeImapServer, verb: str) -> None:
    server.on(f"UID {verb}", [f"* {verb} {HOSTILE}\r\n", "{tag} OK done\r\n"])
    FakeMailbox({u: Msg(u) for u in range(1, 11)}).install(server)


def test_a_search_answer_is_cut_to_the_window_and_deduplicated(
    server_no_sort: FakeImapServer, opener: Opener
) -> None:
    _box(server_no_sort, "SEARCH")
    page = search(opener(server_no_sort), "work", SearchRequest("INBOX", page_size=10), RULES)
    assert [h.uid for h in page.hits] == [7, 5, 3]
    assert page.next_cursor is None and page.considered == 3


def test_a_sort_answer_is_cut_to_the_window_and_deduplicated(
    server: FakeImapServer, opener: Opener
) -> None:
    _box(server, "SORT")
    request = SearchRequest("INBOX", page_size=10, sort="subject")
    page = search(opener(server), "work", request, RULES)
    assert [h.uid for h in page.hits] == [5, 7, 3]
    assert page.next_cursor is None and page.considered == 3


class _Answering:
    """A session whose SEARCH and SORT answers hold values that are no UID of the window."""

    def __init__(self, raw: list[object]) -> None:
        self.raw = raw

    def search(self, criteria: object, charset: object) -> list[object]:
        return self.raw

    def sort(self, tokens: object, criteria: object, charset: object) -> list[object]:
        return self.raw


@pytest.mark.parametrize("use_sort", [False, True])
def test_only_plain_ints_count_as_uids(use_sort: bool) -> None:
    session = _Answering([True, "5", 5.0, None, b"6", 4, 4])
    got = window_uids(session, ("ALL",), None, (1, 10), Order(), use_sort=use_sort)  # type: ignore[arg-type]
    assert got == [4]
    assert all(type(i) is int for i in got)
