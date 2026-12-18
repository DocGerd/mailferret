"""Folders, folder-name validation (T-09) and ``list_aliases`` bounds (L-17, L-21)."""

from __future__ import annotations

from datetime import date

import pytest

from mailferret.aliases import AliasRules
from mailferret.limits import MAX_FOLDER_NAME_BYTES, Limits
from mailferret.query import (
    QueryError,
    folder_entries,
    list_aliases,
    list_folders,
    open_folder,
    resolve_folder,
)
from mailferret.query.folders import display_name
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


@pytest.mark.parametrize(
    "bad",
    ["esc\x1b]52;c;eA==\x07x", "nel\x85x", "c1\x9fx", "del\x7fx", "ls\u2028x", "ps\u2029x"],
)
def test_a_folder_name_with_a_c1_or_separator_control_is_listed_but_never_selectable(
    server: FakeImapServer, opener: Opener, bad: str
) -> None:
    _install(server, "INBOX", bad)
    listing = list_folders(opener(server))
    assert [(f.name, f.selectable) for f in listing.folders] == [("INBOX", True), (bad, False)]
    assert listing.folders[1].total is None
    assert not [c for c in server.commands if _wire(bad) in c.line]
    with pytest.raises(QueryError):
        resolve_folder(opener(server), bad)


def test_a_replacement_character_folder_is_not_confused_with_a_control_one(
    server: FakeImapServer, opener: Opener
) -> None:
    _install(server, "INBOX", "a\ufffdb", "a\x85b")
    listing = list_folders(opener(server))
    assert [(f.name, f.selectable) for f in listing.folders] == [
        ("INBOX", True),
        ("a\ufffdb", True),
        ("a\x85b", False),
    ]
    assert resolve_folder(opener(server), "a\ufffdb") == "a\ufffdb"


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


DIRTY = "Inbox‮txt.exe​"


def _wire(name: str) -> str:
    """The name as a server sends it: modified UTF-7."""
    from imapclient.imap_utf7 import encode

    return encode(name).decode("ascii")


def _install(server: FakeImapServer, *names: str) -> None:
    FakeMailbox({1: Msg(1)}, folders=tuple(_wire(n) for n in names)).install(server)


def test_a_folder_name_is_listed_without_format_controls_and_says_so(
    server: FakeImapServer, opener: Opener
) -> None:
    _install(server, "INBOX", DIRTY)
    listing = list_folders(opener(server), counts=False)
    shown = listing.folders[1]
    assert shown.name == "Inboxtxt.exe" and shown.stripped and shown.selectable
    assert not listing.folders[0].stripped


def test_the_shown_name_is_the_key_resolve_folder_accepts(
    server: FakeImapServer, opener: Opener
) -> None:
    _install(server, "INBOX", DIRTY)
    session = opener(server)
    shown = list_folders(session, counts=False).folders[1].name
    assert resolve_folder(session, shown) == DIRTY
    assert open_folder(session, resolve_folder(session, shown)).display == shown
    assert open_folder(session, DIRTY).stripped


def test_a_name_that_still_carries_a_format_control_is_not_a_key(
    server: FakeImapServer, opener: Opener
) -> None:
    _install(server, "INBOX", DIRTY)
    with pytest.raises(QueryError) as err:
        resolve_folder(opener(server), DIRTY)
    assert err.value.code == "not_found"


@pytest.mark.parametrize(
    "names",
    [
        ("Archive", "Arc​hive"),
        ("Arc​hive", "Archi‮ve"),
    ],
)
def test_two_folders_with_one_cleaned_form_cannot_be_opened(
    server: FakeImapServer, opener: Opener, names: tuple[str, ...]
) -> None:
    _install(server, *names)
    session = opener(server)
    listing = list_folders(session, counts=False)
    assert [f.selectable for f in listing.folders] == [False, False]
    assert len({f.name for f in listing.folders}) == 1
    with pytest.raises(QueryError):
        resolve_folder(session, listing.folders[0].name)


def test_a_folder_whose_name_is_empty_once_cleaned_cannot_be_opened(
    server: FakeImapServer, opener: Opener
) -> None:
    _install(server, "INBOX", "​")
    listing = list_folders(opener(server), counts=False)
    assert listing.folders[1].name == "" and not listing.folders[1].selectable
    assert listing.folders[0].selectable


def test_a_name_over_l41_is_listed_cut_and_cannot_be_opened(
    server: FakeImapServer, opener: Opener
) -> None:
    long = "n" * (MAX_FOLDER_NAME_BYTES + 5)
    _install(server, "INBOX", long)
    session = opener(server)
    listing = list_folders(session)
    cut = listing.folders[1]
    assert cut.cut and not cut.selectable and cut.total is None
    assert len(cut.name.encode()) == MAX_FOLDER_NAME_BYTES
    with pytest.raises(QueryError):
        resolve_folder(session, long)
    with pytest.raises(QueryError):
        resolve_folder(session, cut.name)
    assert not [c for c in server.commands if c.verb == "STATUS" and "nnnn" in c.line]


def test_a_name_at_l41_is_not_cut(server: FakeImapServer, opener: Opener) -> None:
    name = "é" * (MAX_FOLDER_NAME_BYTES // 2)
    _install(server, name)
    session = opener(server)
    assert not list_folders(session, counts=False).folders[0].cut
    assert resolve_folder(session, name) == name


@pytest.mark.parametrize("variant", ["Inbox\u200b", "inbox\u200b", "IN\u200dBOX", "INBOX\u200b"])
def test_a_name_that_cleans_to_an_inbox_variant_never_opens_inbox_and_inbox_stays_open(
    server: FakeImapServer, opener: Opener, variant: str
) -> None:
    _install(server, "INBOX", variant)
    session = opener(server)
    listing = list_folders(session, counts=False)
    assert [f.selectable for f in listing.folders] == [True, False]
    for asked in ("INBOX", "inbox", "Inbox"):
        assert resolve_folder(session, asked) == "INBOX"


def test_an_inbox_variant_alone_is_not_found(server: FakeImapServer, opener: Opener) -> None:
    _install(server, "Inbox\u200b", "Other")
    session = opener(server)
    assert [f.selectable for f in list_folders(session, counts=False).folders] == [False, True]
    with pytest.raises(QueryError):
        resolve_folder(session, "Inbox")


@pytest.mark.parametrize("name", ["\u0131nbox", "\u0131nbox\u200b"])
def test_a_dotless_i_name_is_its_own_folder_and_never_folds_to_inbox(
    server: FakeImapServer, opener: Opener, name: str
) -> None:
    _install(server, "INBOX", name)
    session = opener(server)
    assert [f.selectable for f in list_folders(session, counts=False).folders] == [True, True]
    assert resolve_folder(session, "\u0131nbox") == name
    assert resolve_folder(session, "inbox") == "INBOX"


FILLERS = [
    0x034F,
    0x115F,
    0x1160,
    0x17B4,
    0x17B5,
    0x2800,
    0x3164,
    0xFFA0,
    0xFFFC,
    0xFE0E,
    0xFE0F,
    0xE0100,
]


@pytest.mark.parametrize("code", FILLERS)
def test_display_name_strips_every_blank_filler(code: int) -> None:
    assert display_name(f"Ar{chr(code)}chive") == ("Archive", True)


@pytest.mark.parametrize("code", FILLERS)
def test_a_folder_with_a_filler_is_listed_clean_and_opens_by_the_shown_name(
    server: FakeImapServer, opener: Opener, code: int
) -> None:
    raw = f"Ar{chr(code)}chive"
    _install(server, "INBOX", raw)
    session = opener(server)
    shown = list_folders(session, counts=False).folders[1]
    assert (shown.name, shown.stripped, shown.selectable) == ("Archive", True, True)
    assert resolve_folder(session, "Archive") == raw
    with pytest.raises(QueryError):
        resolve_folder(session, raw)


@pytest.mark.parametrize("code", [0x2800, 0xFFFC, 0x3164])
def test_a_folder_that_is_only_fillers_cannot_be_opened(
    server: FakeImapServer, opener: Opener, code: int
) -> None:
    _install(server, "INBOX", chr(code) * 2)
    folder = list_folders(opener(server), counts=False).folders[1]
    assert folder.name == "" and folder.stripped and not folder.selectable


@pytest.mark.parametrize("code", [0x2800, 0xFFFC, 0x3164, 0xFE0E, 0xFE0F])
def test_a_filler_that_cleans_to_inbox_never_opens_inbox_and_inbox_stays_open(
    server: FakeImapServer, opener: Opener, code: int
) -> None:
    _install(server, "INBOX", f"INBOX{chr(code)}", f"in{chr(code)}box")
    session = opener(server)
    assert [f.selectable for f in list_folders(session, counts=False).folders] == [
        True,
        False,
        False,
    ]
    assert resolve_folder(session, "inbox") == "INBOX"


@pytest.mark.parametrize("code", [0x2800, 0xFFFC, 0x3164, 0xFE0F])
def test_two_folders_that_differ_by_a_filler_cannot_be_opened(
    server: FakeImapServer, opener: Opener, code: int
) -> None:
    _install(server, "Archive", f"Archive{chr(code)}")
    session = opener(server)
    assert [f.selectable for f in list_folders(session, counts=False).folders] == [False, False]
    with pytest.raises(QueryError):
        resolve_folder(session, "Archive")


@pytest.mark.parametrize(
    "name", ["\U0001f4c1\ufe0f Projects", "\u2764\ufe0f", "Mail \U0001f4ea\ufe0f"]
)
def test_an_emoji_presentation_selector_in_a_folder_name_is_kept(
    server: FakeImapServer, opener: Opener, name: str
) -> None:
    assert display_name(name) == (name, False)
    _install(server, "INBOX", name)
    session = opener(server)
    folder = list_folders(session, counts=False).folders[1]
    assert (folder.name, folder.stripped, folder.selectable) == (name, False, True)
    assert resolve_folder(session, name) == name


def test_a_selector_after_inbox_is_not_a_second_inbox(
    server: FakeImapServer, opener: Opener
) -> None:
    _install(server, "INBOX", "INBOX\ufe0f")
    session = opener(server)
    folders = list_folders(session, counts=False).folders
    assert [(f.name, f.stripped, f.selectable) for f in folders] == [
        ("INBOX", False, True),
        ("INBOX", True, False),
    ]
    assert resolve_folder(session, "INBOX") == "INBOX"


@pytest.mark.parametrize("name", ["Mail\u00a9", "Mail\u2122", "Mail\u2139", "Mail\u203c"])
def test_two_names_that_differ_only_by_a_kept_selector_cannot_be_opened(
    server: FakeImapServer, opener: Opener, name: str
) -> None:
    _install(server, name, name + "\ufe0f")
    session = opener(server)
    assert [f.selectable for f in list_folders(session, counts=False).folders] == [False, False]
    for asked in (name, name + "\ufe0f"):
        with pytest.raises(QueryError):
            resolve_folder(session, asked)


@pytest.mark.parametrize("name", ["1\ufe0f\u20e3 One", "#\ufe0f\u20e3", "\u2139\ufe0f Info"])
def test_a_keycap_or_info_selector_in_a_folder_name_is_kept(
    server: FakeImapServer, opener: Opener, name: str
) -> None:
    assert display_name(name) == (name, False)
    _install(server, "INBOX", name)
    assert resolve_folder(opener(server), name) == name


@pytest.mark.parametrize("special_use", [False, True])
def test_folder_entries_of_well_formed_lines_skip_nothing(
    server: FakeImapServer, opener: Opener, special_use: bool
) -> None:
    server.on(
        "LIST",
        [b'* LIST (\\Trash) "/" Trash\r\n', b"* LIST () NIL 1234\r\n", "{tag} OK done\r\n"],
    )
    session = opener(server)
    got = folder_entries(session, special_use=special_use)
    assert [(e.name, e.delimiter, e.attributes) for e in got.entries] == [
        ("Trash", "/", frozenset({"\\trash"})),
        ("1234", None, frozenset()),
    ]
    assert got.skipped == 0


_BAD_LISTS = [
    ([b'* LIST (\\Trash) "/" NIL\r\n'], 1),
    ([b'* LIST \\Trash "/" T\r\n'], 1),
    ([b'* LIST (\\Trash) "/" Deleted Items Old Stuff\r\n'], 1),
    ([b'* LIST () 5 "T"\r\n'], 1),
    ([b'* LIST () "ab" "V"\r\n'], 1),
    ([b'* LIST (5) "/" "Z"\r\n'], 1),
]


@pytest.mark.parametrize(("lines", "skipped"), _BAD_LISTS)
@pytest.mark.parametrize("special_use", [False, True])
def test_folder_entries_report_every_entry_they_cannot_read(
    server: FakeImapServer,
    opener: Opener,
    lines: list[bytes],
    skipped: int,
    special_use: bool,
) -> None:
    server.on("LIST", [*lines, "{tag} OK done\r\n"])
    session = opener(server)
    got = folder_entries(session, special_use=special_use)
    assert got.skipped == skipped


def test_folder_entries_do_not_lose_an_entry_behind_a_shifted_line(
    server: FakeImapServer, opener: Opener
) -> None:
    lines = [b'* LIST () "/" My Mail\r\n', b'* LIST (\\Trash) "/" Trash\r\n']
    server.on("LIST", [*lines, "{tag} OK done\r\n"])
    got = folder_entries(opener(server), special_use=True)
    assert got.skipped >= 1
    assert not any(e.name == "Trash" for e in got.entries)


def test_folder_entries_keep_a_short_last_group_as_skipped(
    server: FakeImapServer, opener: Opener
) -> None:
    lines = [b'* LIST () "/" "A"\r\n', b'* LIST (\\Trash) "/"\r\n']
    server.on("LIST", [*lines, "{tag} OK done\r\n"])
    got = folder_entries(opener(server), special_use=True)
    assert [e.name for e in got.entries] == ["A"]
    assert got.skipped == 1


def test_a_special_use_name_decodes_like_the_plain_one(
    server: FakeImapServer, opener: Opener
) -> None:
    server.on("LIST", [b'* LIST (\\Drafts) "/" "Entw&APw-rfe"\r\n', "{tag} OK done\r\n"])
    session = opener(server)
    plain = folder_entries(session)
    special = folder_entries(session, special_use=True)
    assert [e.name for e in plain.entries] == [e.name for e in special.entries] == ["Entw\u00fcrfe"]


def test_folder_entries_count_exact_skips_for_a_lone_nil_name(
    server: FakeImapServer, opener: Opener
) -> None:
    server.on("LIST", [b'* LIST (\\Trash) "/" NIL\r\n', "{tag} OK done\r\n"])
    session = opener(server)
    got = folder_entries(session)
    assert (got.entries, got.skipped) == ((), 1)


def test_folder_entries_wire_line_depends_on_special_use(
    server: FakeImapServer, opener: Opener
) -> None:
    server.on("LIST", [b'* LIST () "/" INBOX\r\n', "{tag} OK done\r\n"])
    session = opener(server)
    folder_entries(session)
    folder_entries(session, special_use=True)
    lines = [c.line.split(" ", 1)[1] for c in server.commands if c.verb == "LIST"]
    assert lines == ['LIST "" "*"', 'LIST "" "*" RETURN (SPECIAL-USE)']


def test_folder_entries_give_the_server_name_and_the_display_form(
    server: FakeImapServer, opener: Opener
) -> None:
    _install(server, "INBOX", "a\u200bb")
    got = folder_entries(opener(server))
    assert [(e.name, e.display) for e in got.entries] == [("INBOX", "INBOX"), ("a\u200bb", "ab")]
