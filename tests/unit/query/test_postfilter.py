"""Post-filters (A§2.6, T-09), batch sizing (A§2.2, T-08) and the unreadable structure."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import pytest

from mailferret.aliases import AliasRules
from mailferret.imap import LiteralItem, max_messages
from mailferret.imap.caps import unclamped_total
from mailferret.limits import FETCH_LINE_ALLOWANCE_BYTES, KIB, MIB, Limits
from mailferret.query import (
    QueryError,
    SearchFilters,
    SearchRequest,
    batch_size,
    build_criteria,
    fetch_batched,
    search,
)
from mailferret.query.postfilter import PostFilter, header_item, parse_header_block
from tests.fixtures import mime_generators as gen
from tests.support.imap_fake import Command, FakeImapServer, Part
from tests.unit.query.conftest import Opener
from tests.unit.query.mailbox import ATTACHED, PDF, STRUCTURE, FakeMailbox, Msg

ACCOUNT = "work"
_EXAMINED = "* 1 EXISTS\r\n* OK [UIDVALIDITY 7] ok\r\n{tag} OK done\r\n"
RULES = AliasRules.create(domains=["alias.test"])


def _alias_box(server: FakeImapServer) -> FakeMailbox:
    headers = {
        1: b"Delivered-To: shop@alias.test\r\nTo: me@elsewhere.test\r\n",
        2: b"Delivered-To: other@alias.test\r\nTo: shop@alias.test\r\n",
        3: b"To: shop@alias.test, other@alias.test\r\n",
        4: b"To: xshop@alias.test\r\n",
        5: b"To: shop@elsewhere.test\r\n",
        6: b"To: SHOP@Alias.Test\r\n",
        7: b"Subject: none\r\n",
    }
    box = FakeMailbox({u: Msg(u, h) for u, h in headers.items()})
    box.install(server)
    return box


def _found(session: Any, alias: str, limits: Limits | None = None) -> list[int]:
    request = SearchRequest("INBOX", SearchFilters(alias=alias))
    return [h.uid for h in search(session, ACCOUNT, request, RULES, limits).hits]


def test_an_exact_alias_matches_only_the_resolved_alias(
    server: FakeImapServer, opener: Opener
) -> None:
    _alias_box(server)
    session = opener(server)
    assert _found(session, "shop@alias.test") == [6, 3, 1]
    assert _found(session, "other@alias.test") == [2]
    assert _found(session, "nobody@alias.test") == []


def test_a_wildcard_alias_matches_the_resolved_alias_only(
    server: FakeImapServer, opener: Opener
) -> None:
    _alias_box(server)
    session = opener(server)
    assert _found(session, "sh*@alias.test") == [6, 3, 1]
    assert _found(session, "*shop@alias.test") == [6, 4, 3, 1]
    assert _found(session, "?ther@alias.test") == [2]
    assert _found(session, "*") == [6, 4, 3, 2, 1]


def test_the_prefilter_goes_to_the_server_as_literals_and_a_scan_is_not_a_miss(
    server: FakeImapServer, opener: Opener
) -> None:
    box = _alias_box(server)
    _found(opener(server), "shop@alias.test")
    assert box.searches[0].count("OR") >= 3 and "HEADER" in box.searches[0]
    assert "<literal 15>shop@alias.test" in server.wire
    fetched = [line for line in box.fetch_lines if "HEADER.FIELDS" in line]
    assert fetched and all("BODY.PEEK[HEADER.FIELDS (" in line for line in fetched)


def test_header_names_the_guard_would_refuse_are_quoted() -> None:
    assert header_item(("To", "X-Original-To")) == "BODY.PEEK[HEADER.FIELDS (To X-Original-To)]"
    assert header_item(("a,b", "c[d")) == 'BODY.PEEK[HEADER.FIELDS ("a,b" "c[d")]'


def test_a_header_name_with_odd_characters_still_searches(
    server: FakeImapServer, opener: Opener
) -> None:
    rules = AliasRules.create(domains=["alias.test"], header_priority=["X,Odd[1]"[:6], "To"])
    box = _alias_box(server)
    request = SearchRequest("INBOX", SearchFilters(alias="shop@alias.test"))
    page = search(opener(server), ACCOUNT, request, rules)
    assert [h.uid for h in page.hits] == [6, 3, 2]
    assert any('"X,ODD["' in line for line in box.fetch_lines)


def test_the_header_block_is_unfolded_and_lower_cased() -> None:
    block = b"To: a@x.test,\r\n b@x.test\r\nto: c@x.test\r\nbad line\r\n  stray\r\nCc:d@x.test\r\n"
    assert parse_header_block(block) == {
        "to": [b"a@x.test, b@x.test", b"c@x.test"],
        "cc": [b"d@x.test"],
    }


def test_has_attachment_keeps_messages_with_an_attachment_part(
    server: FakeImapServer, opener: Opener
) -> None:
    box = FakeMailbox({u: Msg(u) for u in range(1, 8)})
    for uid in (2, 5):
        box.messages[uid].structure = ATTACHED
    box.install(server)
    request = SearchRequest("INBOX", SearchFilters(has_attachment=True))
    page = search(opener(server), ACCOUNT, request, RULES)
    assert [h.uid for h in page.hits] == [5, 2]
    assert not page.truncated and page.next_cursor is None


def test_has_attachment_keeps_a_forwarded_message_and_only_that(
    server: FakeImapServer, opener: Opener
) -> None:
    box = FakeMailbox({u: Msg(u) for u in range(1, 5)})
    forward = gen.Multi("mixed", (gen.Leaf(), gen.Forwarded(gen.Leaf())))
    wrapped = gen.Multi("mixed", (gen.Leaf(), gen.Forwarded(gen.Leaf(), "base64")))
    box.messages[2].structure = gen.forwarded_wire(forward)
    box.messages[3].structure = gen.forwarded_wire(wrapped)
    box.install(server)
    request = SearchRequest("INBOX", SearchFilters(has_attachment=True))
    page = search(opener(server), ACCOUNT, request, RULES)
    assert [h.uid for h in page.hits] == [3, 2]
    assert not page.truncated and page.notes == ()


def test_a_structure_too_deep_for_the_parser_is_unusable_and_the_session_lives(
    server: FakeImapServer, opener: Opener
) -> None:
    """imapclient raises RecursionError on deep nesting: the message is unusable, the rest fine."""
    depth = 3000
    leaf = '("TEXT" "PLAIN" NIL NIL NIL "7BIT" 1 1 NIL NIL NIL NIL)'
    box = FakeMailbox({u: Msg(u) for u in range(1, 6)})
    box.messages[3].structure = "(" * depth + leaf + ' "MIXED" NIL NIL NIL)' * depth
    box.messages[4].structure = ATTACHED
    box.install(server)
    session = opener(server)
    request = SearchRequest("INBOX", SearchFilters(has_attachment=True))
    page = search(session, ACCOUNT, request, RULES)
    assert [h.uid for h in page.hits] == [4]
    assert page.truncated
    assert [(n.kind, n.uid) for n in page.notes] == [("unreadable", 3)]
    assert session.usable
    assert session.noop() is None


def _batch(uids: Sequence[int], line: int, literal: int) -> list[Part]:
    parts: list[Part] = []
    pad = "x" * (line - 60)
    for uid in uids:
        head = f'* {uid} FETCH (UID {uid} BODYSTRUCTURE ("TEXT" "PLAIN" ("X" "{pad}")) '.encode()
        parts.append(head + b"BODY[HEADER.FIELDS (TO)] {%d}\r\n" % literal)
        parts.append(b"x" * literal + b")\r\n")
    return parts


def test_a_full_batch_with_every_message_at_its_caps_completes(
    server: FakeImapServer, opener: Opener
) -> None:
    """T-08: a batch sized by the batch layer, each message at its literal and line caps."""
    limits = Limits()
    item = LiteralItem.HEADER
    n = batch_size(limits, item)
    assert 1 < n <= limits.fetch_batch_size
    from mailferret.limits import LINE_OVERHEAD_BYTES

    line = FETCH_LINE_ALLOWANCE_BYTES - 2 * LINE_OVERHEAD_BYTES - 2

    def handler(cmd: Command) -> Sequence[Part]:
        uids = [int(u) for u in cmd.line.split(" ")[3].split(",")]
        return [*_batch(uids, line, limits.max_header_bytes), "{tag} OK done\r\n"]

    server.on("UID FETCH", handler)
    server.on("EXAMINE", [_EXAMINED])
    session = opener(server)
    session.examine("INBOX")
    uids = list(range(1, n + 1))
    got = fetch_batched(
        session, uids, ["BODYSTRUCTURE", "BODY.PEEK[HEADER.FIELDS (TO)]"], item, limits
    )
    assert sorted(got.data) == uids and not got.failed and not got.skipped
    assert session.usable


@pytest.mark.parametrize(
    "limits",
    [
        Limits(),
        Limits(max_command_response_bytes=4 * MIB),
        Limits(max_header_bytes=4 * KIB),
        Limits(max_line_bytes=300 * KIB, max_response_line_bytes=1 * MIB),
        Limits(max_message_bytes=MIB, max_line_bytes=512 * KIB),
    ],
)
@pytest.mark.parametrize("item", [None, LiteralItem.HEADER, LiteralItem.PART, LiteralItem.MESSAGE])
def test_batches_never_exceed_the_total_or_the_line_total(
    limits: Limits, item: LiteralItem | None
) -> None:
    n = batch_size(limits, item)
    assert n <= limits.fetch_batch_size
    if n:
        assert unclamped_total(limits, item, n) <= limits.max_command_response_bytes
        assert (
            n * FETCH_LINE_ALLOWANCE_BYTES + limits.max_line_bytes <= limits.max_response_line_bytes
        )
        assert n <= max_messages(limits, item)
    assert n == 0 or batch_size(limits, item) == min(limits.fetch_batch_size, n)


def _refused(
    server: FakeImapServer, opener: Opener, limits: Limits, filters: SearchFilters
) -> None:
    session = opener(server, limits)
    with pytest.raises(QueryError) as err:
        search(session, ACCOUNT, SearchRequest("INBOX", filters), RULES, limits)
    assert (err.value.code, err.value.limit) == ("limit_exceeded", "L-26")
    assert not [c for c in server.commands if c.verb in ("LIST", "EXAMINE", "UID")]


def test_a_header_post_filter_that_cannot_fit_a_batch_is_refused_before_any_command(
    server: FakeImapServer, opener: Opener
) -> None:
    """L-26: an unevaluated scan is an error, never an empty page that reads as "no match"."""
    limits = Limits(max_command_response_bytes=2 * MIB + 1, max_line_bytes=MIB)
    assert batch_size(limits, None) >= 1
    assert batch_size(limits, LiteralItem.HEADER) == 0
    _alias_box(server)
    _refused(server, opener, limits, SearchFilters(alias="shop@alias.test"))


def test_a_summary_that_cannot_fit_a_batch_is_refused_before_any_command(
    server: FakeImapServer, opener: Opener
) -> None:
    limits = Limits(max_command_response_bytes=MIB + 1, max_line_bytes=MIB)
    assert batch_size(limits, None) == 0
    _alias_box(server)
    _refused(server, opener, limits, SearchFilters())


def test_a_chunk_that_cannot_be_fetched_is_unevaluated_not_a_miss() -> None:
    limits = Limits(max_command_response_bytes=MIB + 1, max_line_bytes=MIB)
    post = PostFilter(
        build_criteria(SearchFilters(alias="shop@alias.test"), RULES, limits), RULES, limits
    )
    verdicts, notes = post.evaluate(None, [1, 2, 3], None)  # type: ignore[arg-type]
    assert [(v.uid, v.evaluated) for v in verdicts] == [(1, False), (2, False), (3, False)]
    assert [(n.kind, n.limit) for n in notes] == [("limit_exceeded", "L-26")]


def test_headers_beyond_the_value_and_address_caps_make_the_scan_truncated(
    server: FakeImapServer, opener: Opener
) -> None:
    """L-30/L-31: an alias hidden past a cap is "could not tell", never "no match"."""
    limits = Limits(max_header_values=2, max_header_addresses=3)
    filler = b"To: a@elsewhere.test\r\n"
    headers = {
        1: filler * 2 + b"To: shop@alias.test\r\n",
        2: b"To: a@elsewhere.test, b@elsewhere.test, c@elsewhere.test, shop@alias.test\r\n",
        3: b"To: shop@alias.test\r\n",
    }
    FakeMailbox({u: Msg(u, h) for u, h in headers.items()}).install(server)
    request = SearchRequest("INBOX", SearchFilters(alias="shop@alias.test"))
    page = search(opener(server, limits), ACCOUNT, request, RULES, limits)
    assert [h.uid for h in page.hits] == [3]
    assert page.truncated
    assert sorted((n.kind, n.uid) for n in page.notes) == [
        ("headers_truncated", 1),
        ("headers_truncated", 2),
    ]


def _text_then_pdf(texts: int) -> str:
    return "(" + STRUCTURE * texts + PDF + ' "MIXED" ("BOUNDARY" "b") NIL NIL NIL)'


def _nested_pdf(depth: int) -> str:
    return "(" * depth + STRUCTURE + PDF + ' "MIXED" NIL NIL NIL)' * depth


def _cut_structure_cases() -> list[tuple[str, Limits, list[tuple[str, str | None]]]]:
    return [
        (_text_then_pdf(5), Limits(max_mime_parts=3), [("limit_exceeded", "L-07")]),
        (_nested_pdf(4), Limits(max_mime_depth=2), [("limit_exceeded", "L-06")]),
        (
            "(" + STRUCTURE + ' ("BAD") "MIXED" NIL NIL NIL)',
            Limits(),
            [("unusable_structure", None)],
        ),
    ]


@pytest.mark.parametrize(("structure", "limits", "notes"), _cut_structure_cases())
def test_a_cut_or_partly_unreadable_structure_is_a_truncated_scan_not_a_miss(
    server: FakeImapServer,
    opener: Opener,
    structure: str,
    limits: Limits,
    notes: list[tuple[str, str | None]],
) -> None:
    """L-06/L-07, A§2.6: an attachment that may lie past the cut is "could not tell"."""
    box = FakeMailbox({1: Msg(1, structure=structure)})
    box.install(server)
    request = SearchRequest("INBOX", SearchFilters(has_attachment=True))
    page = search(opener(server, limits), ACCOUNT, request, RULES, limits)
    assert page.hits == ()
    assert page.truncated
    assert [(n.kind, n.limit) for n in page.notes] == notes


def test_an_alias_cut_in_a_higher_priority_header_is_never_a_clean_answer(
    server: FakeImapServer, opener: Opener
) -> None:
    """L-30/L-31: the cut may hide the header the alias would have come from."""
    limits = Limits(max_header_addresses=3)
    cut = b"a@elsewhere.test, b@elsewhere.test, c@elsewhere.test"
    headers = {
        1: b"Delivered-To: " + cut + b", other@alias.test\r\nTo: shop@alias.test\r\n",
        2: b"To: " + cut + b", shop@alias.test\r\nCc: other@alias.test\r\n",
    }
    FakeMailbox({u: Msg(u, h) for u, h in headers.items()}).install(server)
    session = opener(server, limits)
    for alias, hits in (("shop@alias.test", [1]), ("other@alias.test", [2])):
        request = SearchRequest("INBOX", SearchFilters(alias=alias))
        page = search(session, ACCOUNT, request, RULES, limits)
        assert [h.uid for h in page.hits] == hits
        assert page.truncated
        assert {(n.kind, n.uid) for n in page.notes} == {
            ("headers_truncated", 1),
            ("headers_truncated", 2),
        }
