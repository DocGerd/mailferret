"""Folders, folder-name validation (T-09) and ``list_aliases`` bounds (L-17, L-21)."""

from __future__ import annotations

from datetime import date

import pytest

from mailferret.aliases import AliasRules
from mailferret.limits import Limits
from mailferret.query import QueryError, list_aliases, list_folders, open_folder, resolve_folder
from tests.support.imap_fake import FakeImapServer
from tests.unit.query.conftest import Opener
from tests.unit.query.mailbox import FakeMailbox, Msg

RULES = AliasRules.create(domains=["alias.test"])


def test_folders_come_with_counts(server: FakeImapServer, opener: Opener) -> None:
    FakeMailbox({1: Msg(1)}, folders=("INBOX", "Sent")).install(server)
    listing = list_folders(opener(server))
    assert [f.name for f in listing.folders] == ["INBOX", "Sent"]
    assert [(f.total, f.unseen) for f in listing.folders] == [(1, 1), (1, 1)]
    assert not listing.truncated


def test_the_folder_list_is_cut_at_l21(server: FakeImapServer, opener: Opener) -> None:
    names = tuple(f"f{i}" for i in range(7))
    FakeMailbox({}, folders=names).install(server)
    limits = Limits(max_folders=5)
    listing = list_folders(opener(server, limits), limits, counts=False)
    assert [f.name for f in listing.folders] == list(names[:5])
    assert listing.truncated
    assert not [c for c in server.commands if c.verb == "STATUS"]


def test_a_folder_name_with_a_control_character_is_listed_but_never_sent_back(
    server: FakeImapServer, opener: Opener
) -> None:
    FakeMailbox({}, folders=("INBOX", "bad\x01name")).install(server)
    listing = list_folders(opener(server))
    assert [f.name for f in listing.folders] == ["INBOX", "bad\x01name"]
    assert listing.folders[1].total is None
    assert [c.line for c in server.commands if c.verb == "STATUS"] == [
        c.line for c in server.commands if c.verb == "STATUS" and "INBOX" in c.line
    ]
    with pytest.raises(QueryError):
        resolve_folder(opener(server), "bad\x01name")


@pytest.mark.parametrize("name", ["inbox", "Inbox", "INBOX"])
def test_inbox_matches_whatever_its_case(server: FakeImapServer, opener: Opener, name: str) -> None:
    FakeMailbox({}, folders=("INBOX", "inbox2")).install(server)
    assert resolve_folder(opener(server), name) == "INBOX"


@pytest.mark.parametrize("name", ["Sent", "sent ", "INBOX/", "*", "%", 'a"b'])
def test_only_a_name_that_list_returned_is_a_folder(
    server: FakeImapServer, opener: Opener, name: str
) -> None:
    FakeMailbox({}, folders=("INBOX", "sent")).install(server)
    with pytest.raises(QueryError) as err:
        resolve_folder(opener(server), name)
    assert err.value.code == "not_found"


def test_a_folder_past_l21_is_not_listed_but_can_still_be_opened(
    server: FakeImapServer, opener: Opener
) -> None:
    names = tuple(f"f{i}" for i in range(7))
    FakeMailbox({}, folders=names).install(server)
    limits = Limits(max_folders=5)
    session = opener(server, limits)
    assert "f6" not in [f.name for f in list_folders(session, limits, counts=False).folders]
    assert resolve_folder(session, "f6", limits) == "f6"


def _headers(count: int) -> dict[int, Msg]:
    return {u: Msg(u, b"To: shop%d@alias.test\r\n" % (u % 3)) for u in range(1, count + 1)}


def test_list_aliases_never_fetches_past_the_scan_limit(
    server: FakeImapServer, opener: Opener
) -> None:
    """L-17: the candidates are cut before any fetch, so no message N+1 is pulled."""
    box = FakeMailbox(_headers(40))
    box.install(server)
    limits = Limits(max_alias_scan=10)
    listing = list_aliases(opener(server, limits), "INBOX", RULES, limits, today=date(2024, 6, 1))
    fetched = [u for batch in box.fetches for u in batch]
    assert sorted(fetched) == list(range(31, 41))
    assert listing.scanned == 10 and listing.truncated
    assert sum(a.count for a in listing.aliases) == 10


def test_list_aliases_over_a_small_mailbox_is_complete(
    server: FakeImapServer, opener: Opener
) -> None:
    box = FakeMailbox(_headers(9))
    box.install(server)
    listing = list_aliases(opener(server), "INBOX", RULES, today=date(2024, 6, 1))
    assert listing.scanned == 9 and not listing.truncated
    assert {a.address: a.count for a in listing.aliases} == {
        "shop0@alias.test": 3,
        "shop1@alias.test": 3,
        "shop2@alias.test": 3,
    }
    assert any("SINCE 02-May-2024" in c.line for c in server.commands)


def test_list_aliases_bounds_its_inputs(server: FakeImapServer, opener: Opener) -> None:
    FakeMailbox({}).install(server)
    session = opener(server)
    with pytest.raises(QueryError) as err:
        list_aliases(session, "INBOX", RULES, period_days=Limits().max_alias_period_days + 1)
    assert err.value.limit == "L-17"
    with pytest.raises(QueryError):
        list_aliases(session, "INBOX", RULES, period_days=0)
    with pytest.raises(QueryError):
        list_aliases(session, "INBOX", AliasRules.create())


HOSTILE = ['a"b', "a)b", "a{3}b", "a\\b", 'a\\"b', 'x") (MESSAGES', "a{3+}\\"]


def _quoted_list(names: list[str]) -> list[str]:
    def quote(name: str) -> str:
        return '"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"'

    return [f'* LIST (\\HasNoChildren) "/" {quote(n)}\r\n' for n in names]


def _wire_after_tag(server: FakeImapServer, verb: str) -> list[str]:
    return [c.line.split(" ", 1)[1] for c in server.commands if c.verb == verb]


def test_hostile_folder_names_are_each_one_quoted_command_on_the_wire(
    server: FakeImapServer, opener: Opener
) -> None:
    """T-09: `"`, `)`, `{n}` and `\\` in a LIST-validated name stay inside one quoted string."""
    server.on("LIST", [*_quoted_list(HOSTILE), "{tag} OK done\r\n"])
    server.on("STATUS", ['* STATUS "s" (MESSAGES 1 UNSEEN 1 UIDNEXT 2)\r\n', "{tag} OK done\r\n"])
    server.on(
        "EXAMINE",
        [
            "* 0 EXISTS\r\n* OK [UIDVALIDITY 7] ok\r\n* OK [UIDNEXT 2] ok\r\n",
            "{tag} OK [READ-ONLY] done\r\n",
        ],
    )
    session = opener(server)
    assert [f.name for f in list_folders(session).folders] == HOSTILE
    for name in HOSTILE:
        assert resolve_folder(session, name) == name
        open_folder(session, name)
    assert _wire_after_tag(server, "STATUS") == [
        'STATUS "a\\"b" (MESSAGES UNSEEN)',
        'STATUS "a)b" (MESSAGES UNSEEN)',
        'STATUS "a{3}b" (MESSAGES UNSEEN)',
        'STATUS "a\\\\b" (MESSAGES UNSEEN)',
        'STATUS "a\\\\\\"b" (MESSAGES UNSEEN)',
        'STATUS "x\\") (MESSAGES" (MESSAGES UNSEEN)',
        'STATUS "a{3+}\\\\" (MESSAGES UNSEEN)',
    ]
    assert _wire_after_tag(server, "EXAMINE") == [
        'EXAMINE "a\\"b"',
        'EXAMINE "a)b"',
        'EXAMINE "a{3}b"',
        'EXAMINE "a\\\\b"',
        'EXAMINE "a\\\\\\"b"',
        'EXAMINE "x\\") (MESSAGES"',
        'EXAMINE "a{3+}\\\\"',
    ]


def test_a_folder_name_with_a_line_break_never_reaches_the_wire(
    server: FakeImapServer, opener: Opener
) -> None:
    server.on(
        "LIST",
        [
            '* LIST () "/" "INBOX"\r\n',
            '* LIST () "/" {4}\r\na\r\nb\r\n',
            "{tag} OK done\r\n",
        ],
    )
    server.on("STATUS", ['* STATUS "s" (MESSAGES 1 UNSEEN 1)\r\n', "{tag} OK done\r\n"])
    session = opener(server)
    assert [f.name for f in list_folders(session).folders] == ["INBOX", "a\r\nb"]
    with pytest.raises(QueryError):
        resolve_folder(session, "a\r\nb")
    assert _wire_after_tag(server, "STATUS") == ['STATUS "INBOX" (MESSAGES UNSEEN)']
    assert _wire_after_tag(server, "EXAMINE") == []
