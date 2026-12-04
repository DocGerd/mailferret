"""Alias trust through the query layer: fetch list, ``get_message`` labels and notes (T-XX1)."""

from __future__ import annotations

from datetime import date

from mailferret.aliases import AliasRules
from mailferret.query import SearchFilters, build_criteria, get_message, list_aliases
from mailferret.query.errors import Note
from tests.support.imap_fake import FakeImapServer
from tests.unit.query.conftest import Opener
from tests.unit.query.mailbox import FakeMailbox, Msg
from tests.unit.query.message_box import Stored, build, plain

CYRILLIC_A = chr(0x430)
OWN = "mx.example.com"
RULES = AliasRules.create(domains=["alias.test"], own_mta=OWN)
TOP = f"Received: from relay.example.net by {OWN} with ESMTP; Mon\r\n"
FOREIGN = "Received: from a.example.net by other.example.net with SMTP; Mon\r\n"


def _message(server: FakeImapServer, opener: Opener, header: str, rules: AliasRules = RULES):  # type: ignore[no-untyped-def]
    raw = (header + "Subject: s\r\n\r\n").encode()
    box = build(Stored(1, header=raw, structure=plain(2), parts={"1": b"hi"}))
    box.install(server)
    return get_message(opener(server), "INBOX", 1, box.uidvalidity, rules)


def test_get_message_labels_a_delivered_to_above_the_own_received_trusted(
    server: FakeImapServer, opener: Opener
) -> None:
    got = _message(server, opener, "Delivered-To: shop@alias.test\r\n" + TOP)
    assert (got.alias, got.alias_trust) == ("shop@alias.test", "trusted")
    assert got.notes == ()


def test_get_message_labels_a_forged_delivered_to_claimed(
    server: FakeImapServer, opener: Opener
) -> None:
    got = _message(server, opener, "Delivered-To: shop@alias.test\r\n" + FOREIGN + TOP)
    assert (got.alias, got.alias_trust) == ("shop@alias.test", "claimed")


def test_get_message_notes_a_conflict_and_a_confusable_alias(
    server: FakeImapServer, opener: Opener
) -> None:
    header = "Delivered-To: shop@alias.test\r\n" + TOP + "To: other@alias.test\r\n"
    got = _message(server, opener, header)
    assert Note("alias_conflict") in got.notes


def test_get_message_notes_a_confusable_alias(server: FakeImapServer, opener: Opener) -> None:
    got = _message(server, opener, f"To: p{CYRILLIC_A}ypal@alias.test\r\n")
    assert Note("alias_confusable") in got.notes and got.alias_trust == "claimed"


def test_get_message_reads_received_for_as_claimed(server: FakeImapServer, opener: Opener) -> None:
    got = _message(server, opener, f"Received: from x by {OWN} for <shop@alias.test>; Mon\r\n")
    assert (got.alias, got.alias_trust) == ("shop@alias.test", "claimed")


def test_get_message_notes_l90_when_dropped_received_could_have_held_the_alias(
    server: FakeImapServer, opener: Opener
) -> None:
    hops = "".join(f"Received: from h{i} by h{i + 1}; Mon\r\n" for i in range(80))
    late = "Received: from x by y for <shop@alias.test>; Mon\r\n"
    cut = _message(server, opener, hops + late)
    assert cut.alias is None and Note("limit_exceeded", "L-90") in cut.notes
    assert Note("headers_truncated") not in cut.notes


def test_list_aliases_fetches_received_and_reports_the_weakest_trust(
    server: FakeImapServer, opener: Opener
) -> None:
    messages = {
        1: Msg(1, ("Delivered-To: shop@alias.test\r\n" + TOP).encode()),
        2: Msg(2, ("Delivered-To: shop@alias.test\r\n" + FOREIGN).encode()),
        3: Msg(3, (TOP.rstrip("\r\n")[:-5] + " for <only@alias.test>; Mon\r\n").encode()),
    }
    box = FakeMailbox(messages)
    box.install(server)
    listing = list_aliases(opener(server), "INBOX", RULES, today=date(2024, 6, 1))
    assert any("RECEIVED" in line.upper() for line in box.fetch_lines)
    assert {a.address: (a.count, a.trust) for a in listing.aliases} == {
        "shop@alias.test": (2, "claimed"),
        "only@alias.test": (1, "claimed"),
    }
    assert not listing.truncated


def test_list_aliases_flags_a_confusable_address(server: FakeImapServer, opener: Opener) -> None:
    messages = {
        1: Msg(1, f"To: p{CYRILLIC_A}ypal@alias.test\r\n".encode()),
        2: Msg(2, b"To: shop@alias.test\r\n"),
    }
    FakeMailbox(messages).install(server)
    listing = list_aliases(opener(server), "INBOX", RULES, today=date(2024, 6, 1))
    assert {a.address: a.confusable for a in listing.aliases} == {
        f"p{CYRILLIC_A}ypal@alias.test": True,
        "shop@alias.test": False,
    }


def test_search_does_not_fetch_received_and_list_aliases_does() -> None:
    built = build_criteria(SearchFilters(alias="shop@alias.test"), RULES)
    assert "Received" not in [k for k in built.keys if isinstance(k, str)]
    assert built.alias_headers == RULES.header_priority
    assert RULES.fetch_headers == (*RULES.header_priority, "Received")
    listed = AliasRules.create(["alias.test"], None, ["To", "received"])
    assert listed.fetch_headers == ("To", "received")


def test_search_never_finds_an_alias_known_only_from_received_for(
    server: FakeImapServer, opener: Opener
) -> None:
    from mailferret.query import SearchRequest, search

    received = b"Received: from x by y for <shop@alias.test>; Mon\r\n"
    box = FakeMailbox({1: Msg(1, received), 2: Msg(2, b"To: shop@alias.test\r\n")})
    box.install(server)
    request = SearchRequest("INBOX", SearchFilters(alias="*"))
    hits = search(opener(server), "work", request, RULES).hits
    assert [h.uid for h in hits] == [2]
    assert box.fetch_lines and all("RECEIVED" not in line.upper() for line in box.fetch_lines)
