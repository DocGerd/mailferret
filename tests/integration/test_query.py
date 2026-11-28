"""``query/`` on GreenMail: folders, search, paging, post-filters, two accounts (T-08, T-14)."""

from __future__ import annotations

import dataclasses
from collections.abc import Iterator
from datetime import date

import pytest

from mailferret.aliases import AliasRules
from mailferret.imap import ReadOnlySession, TlsMode
from mailferret.imap import connect as mf_connect
from mailferret.limits import Limits
from mailferret.query import (
    QueryError,
    SearchFilters,
    SearchRequest,
    list_aliases,
    list_folders,
    search,
)
from tests.fixtures.corpus import committed
from tests.integration.conftest import ACCOUNTS, HOST, IMAPS_PORT, Greenmail, connect

ALICE = "alice@example.com"
BOB = "bob@example.com"
FOLDER = "query"
RULES = AliasRules.create(domains=["alias.test"])
COUNT = 120
HOSTILE_SUBJECT = 'say "hi") {3} now'


def _mail(n: int) -> bytes:
    to = "To: me@example.com\r\n"
    delivered = ""
    subject = f"Message {n}"
    body = "plain body\r\n"
    ctype = "Content-Type: text/plain; charset=utf-8\r\n"
    if n % 10 == 0:
        delivered = "Delivered-To: shop@alias.test\r\n"
    elif n % 10 == 5:
        delivered = "Delivered-To: other@alias.test\r\n"
        to = "To: shop@alias.test\r\n"
    if n == 3:
        subject = HOSTILE_SUBJECT
    if n == 4:
        subject = "café crème"
    if n % 25 == 7:
        ctype = 'Content-Type: multipart/mixed; boundary="b"\r\n'
        body = (
            "--b\r\nContent-Type: text/plain\r\n\r\nhello\r\n--b\r\n"
            'Content-Type: application/pdf; name="a.pdf"\r\n'
            'Content-Disposition: attachment; filename="a.pdf"\r\n'
            "Content-Transfer-Encoding: base64\r\n\r\nQUJD\r\n--b--\r\n"
        )
    head = (
        f"From: sender{n}@example.com\r\n{to}{delivered}Subject: {subject}\r\n"
        f"Date: Mon, 01 Jan 2024 10:{n % 60:02d}:00 +0000\r\nMIME-Version: 1.0\r\n{ctype}\r\n"
    )
    return (head + body).encode("utf-8")


@pytest.fixture(scope="module")
def seeded(greenmail: Greenmail) -> Greenmail:
    alice = connect(greenmail.ca_file, ALICE)
    bob = connect(greenmail.ca_file, BOB)
    try:
        alice.create(FOLDER)
        for n in range(1, COUNT + 1):
            assert alice.append(FOLDER, "", None, _mail(n))[0] == "OK"  # type: ignore[arg-type]
        bob.create(FOLDER)
        for message in committed()[:2]:
            assert bob.append(FOLDER, "", None, message.raw)[0] == "OK"  # type: ignore[arg-type]
    finally:
        alice.logout()
        bob.logout()
    return greenmail


def _open(greenmail: Greenmail, account: str, limits: Limits) -> Iterator[ReadOnlySession]:
    session = mf_connect(
        HOST, IMAPS_PORT, TlsMode.IMPLICIT, ca_file=greenmail.ca_file, limits=limits
    )
    try:
        session.login(account, ACCOUNTS[account])
        session.refresh_capabilities()
        yield session
    finally:
        session.close()


@pytest.fixture
def alice(seeded: Greenmail) -> Iterator[ReadOnlySession]:
    yield from _open(seeded, ALICE, Limits())


@pytest.fixture
def bob(seeded: Greenmail) -> Iterator[ReadOnlySession]:
    yield from _open(seeded, BOB, Limits())


def _all(session: ReadOnlySession, request: SearchRequest, account: str) -> list[int]:
    seen: list[int] = []
    while True:
        page = search(session, account, request, RULES)
        seen.extend(h.uid for h in page.hits)
        assert not page.truncated
        if page.next_cursor is None:
            return seen
        request = SearchRequest(
            request.folder, request.filters, request.page_size, page.next_cursor, request.sort
        )


def test_folders_list_with_counts(alice: ReadOnlySession) -> None:
    listing = list_folders(alice)
    counts = {f.name: (f.total, f.unseen) for f in listing.folders}
    assert counts[FOLDER] == (COUNT, COUNT)
    assert counts["INBOX"][0] == len(committed())


def test_paging_through_every_message_newest_first(alice: ReadOnlySession) -> None:
    got = _all(alice, SearchRequest(FOLDER, page_size=17), ALICE)
    assert got == list(range(COUNT, 0, -1))


@pytest.mark.parametrize("sort", ["arrival", "date", "subject", "size"])
def test_the_sort_branch_returns_each_message_once(alice: ReadOnlySession, sort: str) -> None:
    assert alice.capabilities.sort
    request = SearchRequest(FOLDER, page_size=40, sort=sort)  # type: ignore[arg-type]
    got = _all(alice, request, ALICE)
    assert sorted(got) == list(range(1, COUNT + 1))


def test_windows_split_a_folder_and_no_line_passes_l20(seeded: Greenmail) -> None:
    limits = Limits(max_line_bytes=1000)
    for session in _open(seeded, ALICE, limits):
        request = SearchRequest(FOLDER, page_size=50)
        seen: list[int] = []
        while True:
            page = search(session, ALICE, request, RULES, limits)
            seen.extend(h.uid for h in page.hits)
            if page.next_cursor is None:
                break
            request = SearchRequest(FOLDER, page_size=50, cursor=page.next_cursor)
        assert seen == list(range(COUNT, 0, -1))


def test_hostile_text_matches_only_as_text(alice: ReadOnlySession) -> None:
    for text in ('"hi") {3}', 'hi") OR ALL (', "{3}", "\\"):
        page = search(alice, ALICE, SearchRequest(FOLDER, SearchFilters(subject=text)), RULES)
        expected = [3] if "{3}" in text else []
        assert [h.uid for h in page.hits] == expected, text
    page = search(
        alice, ALICE, SearchRequest(FOLDER, SearchFilters(subject=HOSTILE_SUBJECT)), RULES
    )
    assert [(h.uid, h.subject) for h in page.hits] == [(3, HOSTILE_SUBJECT)]


def test_a_non_ascii_text_is_searched_as_utf8(alice: ReadOnlySession) -> None:
    """GreenMail's SORT does not match an 8-bit literal under UTF-8 where its SEARCH does, so
    the SEARCH branch is forced here; the SORT branch is covered above with ASCII text."""
    alice.capabilities = dataclasses.replace(alice.capabilities, sort=False)
    page = search(alice, ALICE, SearchRequest(FOLDER, SearchFilters(subject="caf\u00e9")), RULES)
    assert [h.uid for h in page.hits] == [4]
    assert page.hits[0].subject == "caf\u00e9 cr\u00e8me"


def test_has_attachment_keeps_only_the_multipart_mails(alice: ReadOnlySession) -> None:
    request = SearchRequest(FOLDER, SearchFilters(has_attachment=True), page_size=50)
    got = _all(alice, request, ALICE)
    assert got == sorted((n for n in range(1, COUNT + 1) if n % 25 == 7), reverse=True)


def test_the_alias_filter_matches_only_the_resolved_alias(alice: ReadOnlySession) -> None:
    exact = _all(alice, SearchRequest(FOLDER, SearchFilters(alias="shop@alias.test")), ALICE)
    # n % 10 == 5 carries the alias second, behind another Delivered-To: not its alias.
    assert exact == sorted((n for n in range(1, COUNT + 1) if n % 10 == 0), reverse=True)
    other = _all(alice, SearchRequest(FOLDER, SearchFilters(alias="other@alias.test")), ALICE)
    assert other == sorted((n for n in range(1, COUNT + 1) if n % 10 == 5), reverse=True)
    wild = _all(alice, SearchRequest(FOLDER, SearchFilters(alias="*@alias.test")), ALICE)
    assert wild == sorted((n for n in range(1, COUNT + 1) if n % 5 == 0), reverse=True)


def test_alias_with_other_filters_and_dates(alice: ReadOnlySession) -> None:
    filters = SearchFilters(alias="shop@alias.test", since=date(2000, 1, 1), unseen=True)
    got = _all(alice, SearchRequest(FOLDER, filters, page_size=5), ALICE)
    assert len(got) == COUNT // 10


def test_list_aliases_counts_the_resolved_alias(alice: ReadOnlySession) -> None:
    listing = list_aliases(alice, FOLDER, RULES, period_days=365, today=date.today())
    counts = {a.address: a.count for a in listing.aliases}
    assert counts == {"shop@alias.test": COUNT // 10, "other@alias.test": COUNT // 10}
    assert listing.scanned == COUNT and not listing.truncated


def test_no_search_sets_a_flag(seeded: Greenmail, alice: ReadOnlySession) -> None:
    """R§11: EXAMINE and PEEK only; the flags are the same after every kind of search."""

    def flags() -> list[bytes]:
        conn = connect(seeded.ca_file, ALICE)
        try:
            conn.select(FOLDER, readonly=True)
            return [d for d in conn.fetch("1:*", "(FLAGS)")[1] if isinstance(d, bytes)]
        finally:
            conn.logout()

    before = flags()
    assert before and not any(rb"\Seen" in f for f in before)
    _all(alice, SearchRequest(FOLDER, SearchFilters(has_attachment=True)), ALICE)
    _all(alice, SearchRequest(FOLDER, SearchFilters(alias="*@alias.test")), ALICE)
    _all(alice, SearchRequest(FOLDER, SearchFilters(body="plain")), ALICE)
    list_folders(alice)
    assert flags() == before


def test_two_accounts_do_not_share_results_or_cursors(
    alice: ReadOnlySession, bob: ReadOnlySession
) -> None:
    """T-14: a cursor made for one account is refused for the other, same folder name or not."""
    mine = search(alice, ALICE, SearchRequest(FOLDER, page_size=2), RULES)
    assert mine.next_cursor is not None
    theirs = search(bob, BOB, SearchRequest(FOLDER, page_size=2), RULES)
    assert sorted(h.uid for h in theirs.hits) == [1, 2] and theirs.next_cursor is None
    assert [f.name for f in list_folders(bob).folders] == ["INBOX", FOLDER]
    for folder in (FOLDER, "INBOX"):
        request = SearchRequest(folder, page_size=2, cursor=mine.next_cursor)
        with pytest.raises(QueryError) as err:
            search(bob, BOB, request, RULES)
        assert err.value.code == "invalid_input"
    assert search(bob, BOB, SearchRequest("INBOX"), RULES).hits == ()


def test_a_searching_session_survives_a_hostile_looking_folder_name(
    alice: ReadOnlySession,
) -> None:
    with pytest.raises(QueryError):
        search(alice, ALICE, SearchRequest('INBOX" STORE 1 +FLAGS (\\Seen) "'), RULES)
    assert alice.usable
