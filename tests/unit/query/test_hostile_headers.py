"""Hostile header values: a parser failure costs the value, never the call (T-05, R§11)."""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest

from mailferret.aliases import AliasRules
from mailferret.limits import Limits
from mailferret.query import (
    MessageResult,
    SearchFilters,
    SearchRequest,
    get_message,
    message_text,
    search,
)
from mailferret.query import list_aliases as list_aliases_query
from mailferret.query.errors import Note
from mailferret.query.guarded import guarded_getaddresses, guarded_resolve_alias
from tests.support.imap_fake import FakeImapServer
from tests.unit.query.conftest import Opener
from tests.unit.query.mailbox import FakeMailbox, Msg
from tests.unit.query.message_box import Stored, build, plain

GROUPS = b"g:" * 1500
RULES = AliasRules.create(domains=["alias.test"])


def _fetch(server: FakeImapServer, opener: Opener, header: bytes, **kwargs: Any) -> MessageResult:
    box = build(Stored(1, header=header, structure=plain(2), parts={"1": b"hi"}))
    box.install(server)
    limits = kwargs.get("limits")
    return get_message(opener(server, limits), "INBOX", 1, box.uidvalidity, **kwargs)


def _kinds(result: MessageResult) -> set[str]:
    return {n.kind for n in result.notes}


def _limits(result: MessageResult) -> set[str | None]:
    return {n.limit for n in result.notes if n.kind == "limit_exceeded"}


def test_the_group_syntax_bomb_really_breaks_the_stdlib_parser() -> None:
    assert guarded_getaddresses(GROUPS.decode()) is None
    assert guarded_getaddresses("a@example.com") == [("", "a@example.com")]


def test_repeated_group_syntax_in_an_address_header_does_not_fail_the_message(
    server: FakeImapServer, opener: Opener
) -> None:
    got = _fetch(server, opener, b"To: " + GROUPS + b"\r\nSubject: s\r\n\r\n")
    assert got.body == "hi" and got.headers.subject == "s"
    assert got.headers.to == (GROUPS.decode(),)
    assert "malformed" in _kinds(got)


def test_any_exception_of_the_address_parser_degrades_the_same_way(
    monkeypatch: pytest.MonkeyPatch, server: FakeImapServer, opener: Opener
) -> None:
    def boom(_: list[str]) -> list[tuple[str, str]]:
        raise ValueError

    monkeypatch.setattr("mailferret.query.guarded.getaddresses", boom)
    got = _fetch(server, opener, b"To: a@example.com\r\n\r\n")
    assert got.body == "hi" and got.headers.to == ("a@example.com",)
    assert "malformed" in _kinds(got)


def test_get_message_with_alias_rules_survives_the_group_syntax_bomb(
    server: FakeImapServer, opener: Opener
) -> None:
    got = _fetch(server, opener, b"To: " + GROUPS + b"\r\n\r\n", rules=RULES)
    assert got.alias is None and got.body == "hi"
    assert "malformed" in _kinds(got)


def test_a_failing_alias_resolver_is_guarded(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_: object) -> None:
        raise RecursionError

    monkeypatch.setattr("mailferret.query.guarded.resolve_alias", boom)
    assert guarded_resolve_alias({"to": [b"a@alias.test"]}, RULES, Limits()) is None


def test_search_by_alias_skips_a_message_whose_header_cannot_be_parsed(
    server: FakeImapServer, opener: Opener
) -> None:
    box = FakeMailbox(
        {1: Msg(1, b"To: shop@alias.test\r\n"), 2: Msg(2, b"To: " + GROUPS + b"\r\n")}
    )
    box.install(server)
    request = SearchRequest("INBOX", SearchFilters(alias="*"))
    page = search(opener(server), "work", request, RULES)
    assert [h.uid for h in page.hits] == [1]
    assert any(n.kind == "malformed" and n.uid == 2 for n in page.notes)


def test_list_aliases_counts_the_other_messages_when_one_cannot_be_parsed(
    server: FakeImapServer, opener: Opener
) -> None:
    box = FakeMailbox(
        {
            1: Msg(1, b"To: shop@alias.test\r\n"),
            2: Msg(2, b"To: " + GROUPS + b"\r\n"),
            3: Msg(3, b"To: shop@alias.test\r\n"),
        }
    )
    box.install(server)
    listing = list_aliases_query(opener(server), "INBOX", RULES, today=date(2024, 6, 1))
    assert {a.address: a.count for a in listing.aliases} == {"shop@alias.test": 2}
    assert any(n.kind == "malformed" and n.uid == 2 for n in listing.notes)
    assert listing.truncated is True
    assert listing.scanned == 2


# --- every cut and removal is noted ---------------------------------------------------------


@pytest.mark.parametrize(
    "header",
    [
        "Subject: Hi‮ there",
        "To: Evil‮ Name <a@example.com>",
        "Date: Mon, 1 Jan 2024‮ 10:00:00 +0000",
        "Message-ID: <a‮b@example.com>",
    ],
)
def test_format_characters_in_one_header_are_noted_with_a_clean_body(
    server: FakeImapServer, opener: Opener, header: str
) -> None:
    got = _fetch(server, opener, (header + "\r\n\r\n").encode())
    assert "‮" not in repr(got.headers) and "format_stripped" in _kinds(got)


def test_format_characters_in_a_flag_are_noted(server: FakeImapServer, opener: Opener) -> None:
    box = build(Stored(1, structure=plain(2), parts={"1": b"hi"}, flags="(\\Seen $ev‮il)"))
    box.install(server)
    got = get_message(opener(server), "INBOX", 1, box.uidvalidity)
    assert all("‮" not in f for f in got.flags)
    assert got.flags and "format_stripped" in _kinds(got)


def test_a_clean_message_has_no_notes(server: FakeImapServer, opener: Opener) -> None:
    got = _fetch(server, opener, b"Subject: s\r\nTo: Bob <b@example.com>\r\nDate: x\r\n\r\n")
    assert got.notes == ()


def test_an_overlong_display_name_is_cut_at_l04_and_noted(
    server: FakeImapServer, opener: Opener
) -> None:
    limits = Limits(max_header_value_chars=64)
    header = b"To: " + b"N" * 5000 + b" <a@example.com>\r\n\r\n"
    got = _fetch(server, opener, header, limits=limits)
    assert got.headers.to and all(len(a) <= 64 for a in got.headers.to)
    assert "L-04" in _limits(got)


def test_an_overlong_subject_is_noted_with_l04(server: FakeImapServer, opener: Opener) -> None:
    limits = Limits(max_header_value_chars=64)
    got = _fetch(server, opener, b"Subject: " + b"s" * 500 + b"\r\n\r\n", limits=limits)
    assert got.headers.subject == "s" * 64 and "L-04" in _limits(got)


def test_too_many_header_values_are_noted_with_l30(server: FakeImapServer, opener: Opener) -> None:
    header = b"".join(b"To: u%d@example.com\r\n" % i for i in range(5)) + b"\r\n"
    got = _fetch(server, opener, header, limits=Limits(max_header_values=2))
    assert len(got.headers.to) == 2 and "L-30" in _limits(got)


def test_too_many_addresses_are_noted_with_l31(server: FakeImapServer, opener: Opener) -> None:
    many = b", ".join(b"u%d@example.com" % i for i in range(20))
    limits = Limits(max_header_addresses=5)
    got = _fetch(server, opener, b"To: " + many + b"\r\n\r\n", limits=limits)
    assert len(got.headers.to) == 5 and "L-31" in _limits(got)


def test_a_value_over_l05_is_noted_and_cut() -> None:
    notes = message_text.Notes()
    limits = Limits(max_header_bytes=64)
    out = message_text.header_addresses([b"a@example.com, " * 20], limits, notes)
    assert out and Note("limit_exceeded", "L-05") in notes.items


def test_at_most_l31_addresses_are_formatted(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = 0
    real = message_text._format

    def counting(*args: Any) -> str:
        nonlocal calls
        calls += 1
        return real(*args)

    monkeypatch.setattr(message_text, "_format", counting)
    many = b", ".join(b"u%d@example.com" % i for i in range(2000))
    notes = message_text.Notes()
    out = message_text.header_addresses([many, many], Limits(max_header_addresses=8), notes)
    assert len(out) == 8 and calls == 8
    assert Note("limit_exceeded", "L-31") in notes.items
