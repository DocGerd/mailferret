"""``get_message``: assembly, read-only commands and hostile responses (T-05, T-08)."""

from __future__ import annotations

import base64
import tracemalloc
from collections.abc import Callable, Sequence
from typing import Any

import pytest

from mailferret.aliases import AliasRules
from mailferret.imap import LimitBreach
from mailferret.limits import Limits
from mailferret.query import Deadline, MessageResult, QueryError, get_message
from tests.fixtures import mime_generators as gen
from tests.support.imap_fake import Command, FakeImapServer, Literal, Part
from tests.unit.query.conftest import Opener
from tests.unit.query.mailbox import ATTACHED
from tests.unit.query.message_box import (
    HEADER,
    MessageBox,
    Stored,
    alternative,
    build,
    html,
    plain,
    wire,
)

Fetch = Callable[..., MessageResult]
SHORT_LEAF = '("TEXT" "PLAIN" ())'
SMALL_LINES = Limits(max_line_bytes=4096)


@pytest.fixture
def fetch(server: FakeImapServer, opener: Opener) -> Fetch:
    def run(
        box: MessageBox, uid: int = 1, limits: Limits | None = None, **kwargs: Any
    ) -> MessageResult:
        box.install(server)
        session = opener(server, limits)
        return get_message(session, "INBOX", uid, box.uidvalidity, limits=limits, **kwargs)

    return run


def _kinds(result: MessageResult) -> set[str]:
    return {n.kind for n in result.notes}


def _limits(result: MessageResult) -> set[str | None]:
    return {n.limit for n in result.notes if n.kind == "limit_exceeded"}


def _assert_read_only(server: FakeImapServer, box: MessageBox) -> None:
    for command in server.commands:
        assert command.verb in {"CAPABILITY", "LOGIN", "LIST", "EXAMINE", "UID", "LOGOUT", "NOOP"}
        assert command.verb != "UID" or command.sub == "FETCH"
    assert box.fetch_lines
    for line in box.fetch_lines:
        assert line.count("BODY[") == 0 and "RFC822 " not in line + " " and "STORE" not in line
        assert line.count("BODY.PEEK[") >= 1


def test_plain_message_headers_body_and_flags(server: FakeImapServer, fetch: Fetch) -> None:
    box = build(Stored(1, structure=plain(5), parts={"1": b"Hello"}, size=500, flags="(\\Seen)"))
    got = fetch(box)
    assert got.body == "Hello"
    assert got.body_type == "text/plain"
    assert not got.truncated
    assert got.headers.subject == "Hello"
    assert got.headers.sender == ("Alice <alice@example.com>",)
    assert got.headers.to == ("bob@example.com",)
    assert got.size == 500
    assert got.flags == ("\\Seen",)
    assert got.internal_date is not None
    assert got.folder.uidvalidity == box.uidvalidity
    assert got.notes == ()
    assert got.attachments == () and got.attachments_total == 0
    _assert_read_only(server, box)
    assert "BODY.PEEK[1]<0.2097152>" in box.fetch_lines[-1]


def test_alternative_prefers_plain_and_fetches_only_it(fetch: Fetch) -> None:
    box = build(
        Stored(
            1,
            structure=alternative(plain(5), html(20)),
            parts={"1": b"plain", "2": b"<p>rich</p>"},
        )
    )
    got = fetch(box)
    assert got.body == "plain" and got.body_type == "text/plain"
    assert sum("BODY.PEEK[" in line and "HEADER" not in line for line in box.fetch_lines) == 1
    assert "BODY.PEEK[1]" in box.fetch_lines[-1]


def test_html_only_becomes_text_and_hidden_content_does_not_leak(fetch: Fetch) -> None:
    page = (
        b"<html><head><title>CANARY-HEAD</title><style>p{}</style></head><body>"
        b"<p>Visible text</p><div style='display:none'>CANARY-HIDDEN</div>"
        b"<p hidden>CANARY-ATTR</p><!-- CANARY-COMMENT --><script>CANARY-SCRIPT</script>"
        b"</body></html>"
    )
    got = fetch(build(Stored(1, structure=html(len(page)), parts={"1": page})))
    assert got.body is not None and "Visible text" in got.body
    assert "CANARY" not in got.body
    assert got.body_type == "text/html"
    assert {"hidden_content_removed", "html_structure_removed"} <= _kinds(got)


def test_format_controls_are_stripped_from_body_and_headers(fetch: Fetch) -> None:
    body = "a\u200bb\u202eevil\u2066x\ufeffy".encode()
    header = "Subject: Hi\u200b there\u202e\r\n\r\n".encode()
    got = fetch(build(Stored(1, header=header, structure=plain(len(body)), parts={"1": body})))
    assert got.body == "abevilxy"
    assert got.headers.subject == "Hi there"
    assert "format_stripped" in _kinds(got)


@pytest.mark.parametrize(
    ("charset", "encoding", "payload", "expected"),
    [
        ("ISO-8859-1", "8BIT", "Grüße aus München".encode("latin-1"), "Grüße aus München"),
        ("UTF-8", "BASE64", base64.b64encode("日本語のテキスト".encode()), "日本語のテキスト"),
        ("ISO-8859-1", "QUOTED-PRINTABLE", b"Gr=FC=DFe", "Grüße"),
        ("SHIFT_JIS", "8BIT", "こんにちは".encode("shift_jis"), "こんにちは"),
        ("ISO-8859-1", "8BIT", "Grüße".encode(), "Grüße"),
        ("X-UNKNOWN", "8BIT", "café".encode(), "café"),
    ],
)
def test_charsets_and_transfer_encodings_decode(
    fetch: Fetch, charset: str, encoding: str, payload: bytes, expected: str
) -> None:
    structure = plain(len(payload), charset, encoding)
    got = fetch(build(Stored(1, structure=structure, parts={"1": payload})))
    assert got.body == expected


def test_max_chars_cuts_after_decoding_and_marks_truncated(fetch: Fetch) -> None:
    text = "é" * 100
    got = fetch(build(Stored(1, structure=plain(200), parts={"1": text.encode()})), max_chars=10)
    assert got.body == "é" * 10
    assert got.truncated


def test_max_chars_counts_what_remains_after_the_strip(fetch: Fetch) -> None:
    body = ("​".join("abcdefghij")).encode()
    got = fetch(build(Stored(1, structure=plain(len(body)), parts={"1": body})), max_chars=10)
    assert got.body == "abcdefghij"
    assert not got.truncated


def test_max_chars_is_clamped_to_l03(fetch: Fetch) -> None:
    limits = Limits(max_body_chars=50)
    body = b"a" * 500
    got = fetch(
        build(Stored(1, structure=plain(500), parts={"1": body})), limits=limits, max_chars=10_000
    )
    assert got.body == "a" * 50
    assert got.truncated and "L-03" in _limits(got)


def test_a_part_over_l02_is_range_fetched_and_the_cut_tail_is_dropped(fetch: Fetch) -> None:
    limits = Limits(max_part_bytes=65)
    body = ("é" * 100).encode()
    box = build(Stored(1, structure=plain(len(body)), parts={"1": body}))
    got = fetch(box, limits=limits)
    assert "BODY.PEEK[1]<0.65>" in box.fetch_lines[-1]
    assert got.truncated and "L-02" in _limits(got)
    assert got.body == "é" * 32
    assert "�" not in (got.body or "")


@pytest.mark.parametrize("encoding", ["BASE64", "QUOTED-PRINTABLE"])
def test_a_cut_transfer_encoding_leaves_no_garbage(fetch: Fetch, encoding: str) -> None:
    limits = Limits(max_part_bytes=50)
    payload = base64.encodebytes(b"0123456789" * 40) if encoding == "BASE64" else b"abc=C3=A9" * 40
    got = fetch(
        build(Stored(1, structure=plain(len(payload), "UTF-8", encoding), parts={"1": payload})),
        limits=limits,
    )
    assert got.truncated and "�" not in (got.body or "")


def test_a_range_answer_imapclient_cannot_read_is_asked_again_whole(fetch: Fetch) -> None:
    box = build(Stored(1, structure=plain(5), parts={"1": b"Hello"}, tight=True))
    got = fetch(box)
    assert got.body == "Hello"
    assert "BODY.PEEK[1]<0." in box.fetch_lines[-2] and box.fetch_lines[-1].endswith("[1])")


def test_a_part_over_l02_is_not_asked_again_whole(fetch: Fetch) -> None:
    limits = Limits(max_part_bytes=8)
    box = build(Stored(1, structure=plain(500), parts={"1": b"x" * 500}, tight=True))
    got = fetch(box, limits=limits)
    assert got.body is None and "unreadable" in _kinds(got)
    assert not any(line.endswith("[1])") for line in box.fetch_lines)


def test_an_extra_text_part_is_noted_not_fetched(fetch: Fetch) -> None:
    second = plain(3)
    mixed = f'({plain(5)}{second} "MIXED" ("BOUNDARY" "b") NIL NIL NIL)'
    box = build(Stored(1, structure=mixed, parts={"1": b"first", "2": b"two"}))
    got = fetch(box)
    assert got.body == "first"
    assert "extra_text" in _kinds(got)
    assert not any("BODY.PEEK[2]" in line for line in box.fetch_lines)


def test_attachments_are_listed_and_never_fetched(fetch: Fetch) -> None:
    box = build(Stored(1, structure=ATTACHED, parts={"1": b"see attached"}))
    got = fetch(box)
    assert got.body == "see attached"
    assert [(a.section, a.content_type, a.filename) for a in got.attachments] == [
        ("2", "application/pdf", "a.pdf")
    ]
    assert got.attachments[0].size == 100 and got.attachments[0].disposition == "attachment"
    assert not any("BODY.PEEK[2" in line for line in box.fetch_lines)


def test_attachments_are_listed_up_to_l18(fetch: Fetch) -> None:
    files = [gen.attachment_leaf(f"f{i}.bin".encode()) for i in range(5)]
    structure = wire(gen.multipart([gen.text_leaf(2), *files]))
    got = fetch(
        build(Stored(1, structure=structure, parts={"1": b"hi"})),
        limits=Limits(max_attachments_listed=2),
    )
    assert len(got.attachments) == 2 and got.attachments_total == 5
    assert "L-18" in _limits(got)


def test_a_message_without_a_text_part_has_headers_and_no_body(fetch: Fetch) -> None:
    only = wire(gen.attachment_leaf(b"x.bin", 10))
    box = build(Stored(1, structure=only))
    got = fetch(box)
    assert got.body is None and got.headers.subject == "Hello" and len(got.attachments) == 1
    assert len(box.fetch_lines) == 1


def test_the_alias_resolves_when_rules_are_given(server: FakeImapServer, opener: Opener) -> None:
    header = b"To: Shop <shop@alias.test>\r\nSubject: s\r\n\r\n"
    box = build(Stored(1, header=header, structure=plain(2), parts={"1": b"hi"}))
    box.install(server)
    session = opener(server)
    rules = AliasRules.create(domains=["alias.test"])
    got = get_message(session, "INBOX", 1, box.uidvalidity, rules)
    assert got.alias == "shop@alias.test"
    assert get_message(session, "INBOX", 1, box.uidvalidity).alias is None


def test_header_lists_are_bounded_and_noted(fetch: Fetch) -> None:
    many = ", ".join(f"u{i}@example.com" for i in range(20)).encode()
    header = b"To: " + many + b"\r\n\r\n"
    got = fetch(
        build(Stored(1, header=header, structure=plain(2), parts={"1": b"hi"})),
        limits=Limits(max_header_addresses=5),
    )
    assert len(got.headers.to) == 5
    assert "L-31" in _limits(got)


def test_a_malformed_address_header_is_shown_as_text(fetch: Fetch) -> None:
    header = b"To: <<<broken\r\n\r\n"
    got = fetch(build(Stored(1, header=header, structure=plain(2), parts={"1": b"hi"})))
    assert got.headers.to == ("<<<broken",)


# --- fallback -------------------------------------------------------------------------------


def _raw(body: bytes = b"Body text") -> bytes:
    return HEADER.replace(b"\r\n\r\n", b"\r\nContent-Type: text/plain\r\n\r\n") + body


@pytest.mark.parametrize("structure", [SHORT_LEAF, None, "(((", '("TEXT" "PLAIN" ())'])
def test_an_unusable_structure_falls_back_to_the_whole_message(
    fetch: Fetch, structure: str | None
) -> None:
    raw = _raw()
    box = build(Stored(1, structure=structure, raw=raw, size=len(raw)))
    got = fetch(box)
    assert got.body == "Body text"
    assert "unusable_structure" in _kinds(got)
    assert "BODY.PEEK[]" in box.fetch_lines[-1]


def test_the_fallback_reads_a_multipart_message(fetch: Fetch) -> None:
    raw = (
        HEADER.replace(b"\r\n\r\n", b'\r\nContent-Type: multipart/mixed; boundary="b"\r\n\r\n')
        + b"--b\r\nContent-Type: text/plain\r\n\r\nthe body\r\n--b\r\n"
        b'Content-Type: application/pdf; name="a.pdf"\r\n\r\nQUJD\r\n--b--\r\n'
    )
    got = fetch(build(Stored(1, structure=SHORT_LEAF, raw=raw, size=len(raw))))
    assert got.body == "the body"
    assert [a.filename for a in got.attachments] == ["a.pdf"]


def test_the_fallback_at_exactly_l01_fetches_and_one_over_does_not(
    server: FakeImapServer, opener: Opener
) -> None:
    raw = _raw()
    limits = Limits(max_message_bytes=len(raw))
    at = build(Stored(1, structure=SHORT_LEAF, raw=raw, size=len(raw)))
    at.install(server)
    got = get_message(opener(server, limits), "INBOX", 1, at.uidvalidity, limits=limits)
    assert got.body == "Body text"
    assert "BODY.PEEK[]" in at.fetch_lines[-1]


def test_a_message_over_l01_returns_headers_and_a_note_without_a_body_fetch(
    fetch: Fetch,
) -> None:
    raw = _raw()
    limits = Limits(max_message_bytes=len(raw) - 1)
    box = build(Stored(1, structure=SHORT_LEAF, raw=raw, size=len(raw)))
    got = fetch(box, limits=limits)
    assert got.body is None and got.headers.subject == "Hello"
    assert "unusable_structure" in _kinds(got) and "L-01" in _limits(got)
    assert not any("BODY.PEEK[]" in line for line in box.fetch_lines)


def test_a_missing_size_is_not_fetched_and_is_not_an_l01_breach(fetch: Fetch) -> None:
    box = build(Stored(1, structure=SHORT_LEAF, raw=_raw()))
    head = (
        f"* 1 FETCH (UID 1 FLAGS () BODYSTRUCTURE {SHORT_LEAF} BODY[HEADER] {{{len(HEADER)}}}\r\n"
    )
    reply: list[Part] = [head.encode() + HEADER + b")\r\n", "{tag} OK done\r\n"]
    box.hook = lambda c: reply if "RFC822.SIZE" in c.line else None
    got = fetch(box)
    assert got.body is None and "unreadable" in _kinds(got)
    assert "L-01" not in _limits(got)
    assert not any("BODY.PEEK[]" in line for line in box.fetch_lines)


def test_a_structure_imapclient_cannot_parse_is_asked_again_without_it(
    fetch: Fetch,
) -> None:
    raw = _raw()
    box = build(Stored(1, structure=")(", raw=raw, size=len(raw)))
    got = fetch(box)
    assert got.body == "Body text"
    assert "unusable_structure" in _kinds(got)
    assert any("BODYSTRUCTURE" not in line and "HEADER" in line for line in box.fetch_lines)


# --- errors ---------------------------------------------------------------------------------


def test_a_changed_uidvalidity_is_refused_before_any_fetch(
    server: FakeImapServer, opener: Opener
) -> None:
    box = build(Stored(1, structure=plain(2), parts={"1": b"hi"}), uidvalidity=7)
    box.install(server)
    session = opener(server)
    with pytest.raises(QueryError) as caught:
        get_message(session, "INBOX", 1, 8)
    assert caught.value.code == "invalid_input"
    assert box.fetch_lines == []


def test_a_missing_uid_is_not_found(server: FakeImapServer, opener: Opener) -> None:
    box = build(Stored(1, structure=plain(2), parts={"1": b"hi"}))
    box.install(server)
    with pytest.raises(QueryError) as caught:
        get_message(opener(server), "INBOX", 2, box.uidvalidity)
    assert caught.value.code == "not_found"


def test_an_unknown_folder_is_not_found(server: FakeImapServer, opener: Opener) -> None:
    box = build(Stored(1, structure=plain(2), parts={"1": b"hi"}))
    box.install(server)
    with pytest.raises(QueryError) as caught:
        get_message(opener(server), "Nope", 1, box.uidvalidity)
    assert caught.value.code == "not_found"
    assert box.fetch_lines == []


@pytest.mark.parametrize(
    ("uid", "validity", "max_chars"),
    [(0, 7, None), (True, 7, None), ("1", 7, None), (1, 0, None), (1, 7, 0), (1, 7, True)],
)
def test_bad_inputs_are_refused_before_any_command(
    server: FakeImapServer, opener: Opener, uid: object, validity: object, max_chars: object
) -> None:
    box = build(Stored(1, structure=plain(2), parts={"1": b"hi"}))
    box.install(server)
    session = opener(server)
    before = len(server.commands)
    with pytest.raises(QueryError) as caught:
        get_message(session, "INBOX", uid, validity, max_chars=max_chars)  # type: ignore[arg-type]
    assert caught.value.code == "invalid_input"
    assert len(server.commands) == before


def test_a_header_block_the_server_leaves_out_is_a_server_error(
    server: FakeImapServer, opener: Opener
) -> None:
    box = build(Stored(1, structure=plain(2), parts={"1": b"hi"}))
    box.hook = lambda c: ["* 1 FETCH (UID 1 FLAGS ())\r\n", "{tag} OK done\r\n"]
    box.install(server)
    with pytest.raises(QueryError) as caught:
        get_message(opener(server), "INBOX", 1, box.uidvalidity)
    assert caught.value.code == "server_error"


def test_a_part_the_server_does_not_return_is_noted_unreadable(fetch: Fetch) -> None:
    box = build(Stored(1, structure=plain(2), parts={"1": b"hi"}))

    def hook(cmd: Command) -> Sequence[Part] | None:
        if "BODY.PEEK[1]" in cmd.line:
            return ["* 1 FETCH (UID 1)\r\n", "{tag} OK done\r\n"]
        return None

    box.hook = hook
    got = fetch(box)
    assert got.body is None and "unreadable" in _kinds(got)


# --- hostile responses (T-05, T-08) ---------------------------------------------------------


def _oversize_part(limit: int) -> Callable[[Command], Sequence[Part] | None]:
    def hook(cmd: Command) -> Sequence[Part] | None:
        if "BODY.PEEK[1]" not in cmd.line:
            return None
        return [Literal(limit * 4, prefix=b"* 1 FETCH (UID 1 BODY[1]<0> "), "{tag} OK done\r\n"]

    return hook


def test_a_part_literal_over_l02_aborts_without_being_read(
    server: FakeImapServer, opener: Opener
) -> None:
    limits = Limits(max_part_bytes=1024)
    box = build(Stored(1, structure=plain(2), parts={"1": b"hi"}))
    box.hook = _oversize_part(1024)
    box.install(server)
    session = opener(server, limits)
    with pytest.raises(LimitBreach):
        get_message(session, "INBOX", 1, box.uidvalidity, limits=limits)
    assert not session.usable


def test_a_server_that_ignores_the_range_cannot_pull_more_than_l02(
    server: FakeImapServer, opener: Opener
) -> None:
    limits = Limits(max_part_bytes=1024)
    big = b"a" * 100_000
    box = build(Stored(1, structure=plain(len(big)), parts={"1": big}, ignore_range=True))
    box.install(server)
    session = opener(server, limits)
    with pytest.raises(LimitBreach):
        get_message(session, "INBOX", 1, box.uidvalidity, limits=limits)


def test_a_header_literal_over_l05_aborts(server: FakeImapServer, opener: Opener) -> None:
    limits = Limits(max_header_bytes=1024)
    box = build(Stored(1, header=b"X: " + b"a" * 100_000 + b"\r\n\r\n", structure=plain(2)))
    box.install(server)
    session = opener(server, limits)
    with pytest.raises(LimitBreach):
        get_message(session, "INBOX", 1, box.uidvalidity, limits=limits)


def test_a_lying_size_cannot_pull_more_than_l01(server: FakeImapServer, opener: Opener) -> None:
    limits = Limits(max_message_bytes=2048)
    box = build(Stored(1, structure=SHORT_LEAF, raw=_raw(b"a" * 100_000), size=100))
    box.install(server)
    session = opener(server, limits)
    with pytest.raises(LimitBreach):
        get_message(session, "INBOX", 1, box.uidvalidity, limits=limits)


def test_a_declared_2_gib_part_is_still_range_fetched(fetch: Fetch) -> None:
    structure = wire(gen.declared_size_bodystructure(2**31))
    box = build(Stored(1, structure=structure, parts={"1": b"tiny"}))
    got = fetch(box)
    assert got.body == "tiny"
    assert "L-02" in _limits(got)
    assert "BODY.PEEK[1]<0.2097152>" in box.fetch_lines[-1]


@pytest.mark.parametrize("count", [300, 10_000])
def test_a_wide_structure_is_bounded_by_l07(fetch: Fetch, count: int) -> None:
    structure = wire(gen.wide_bodystructure(count))
    box = build(Stored(1, structure=structure, parts={"1": b"x"}))
    tracemalloc.start()
    try:
        try:
            got = fetch(box)
        except LimitBreach:
            return
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 64 * 1024 * 1024
    assert len(got.attachments) <= Limits().max_attachments_listed
    assert len(got.notes) <= 8
    assert "L-07" in _limits(got) or "unusable_structure" in _kinds(got)


@pytest.mark.parametrize("depth", [20, 1000])
def test_a_deep_structure_is_bounded_by_l06(fetch: Fetch, depth: int) -> None:
    leaf = '("TEXT" "PLAIN" ("CHARSET" "UTF-8") NIL NIL "7BIT" 1 1 NIL NIL NIL NIL)'
    structure = "(" * depth + leaf + ' "MIXED" ("BOUNDARY" "b") NIL NIL NIL)' * depth
    raw = _raw()
    box = build(Stored(1, structure=structure, parts={"1": b"x"}, raw=raw, size=len(raw)))
    got = fetch(box)
    assert "L-06" in _limits(got) or "unusable_structure" in _kinds(got)


def test_a_summary_line_over_l20_is_a_breach(server: FakeImapServer, opener: Opener) -> None:
    box = build(Stored(1, structure=plain(2), parts={"1": b"hi"}))
    flags = "(" + " ".join(["\\a"] * 4_000) + ")"
    box.hook = lambda c: (
        [f"* 1 FETCH (UID 1 FLAGS {flags})\r\n", "{tag} OK done\r\n"]
        if "RFC822.SIZE" in c.line
        else None
    )
    box.install(server)
    session = opener(server, SMALL_LINES)
    with pytest.raises(LimitBreach):
        get_message(session, "INBOX", 1, box.uidvalidity, limits=SMALL_LINES)


def test_the_whole_part_retry_is_capped_at_l02_whatever_size_it_declares(
    server: FakeImapServer, opener: Opener
) -> None:
    limits = Limits(max_part_bytes=1024)
    box = build(Stored(1, structure=plain(5), parts={"1": b"a" * 100_000}, tight=True))
    box.install(server)
    session = opener(server, limits)
    with pytest.raises(LimitBreach):
        get_message(session, "INBOX", 1, box.uidvalidity, limits=limits)
    assert box.fetch_lines[-1].endswith("[1])")


# --- fault isolation and the L-26 paths -------------------------------------------------------


def test_a_part_that_fails_to_render_costs_only_the_body(
    monkeypatch: pytest.MonkeyPatch, fetch: Fetch
) -> None:
    def boom(*_: object, **__: object) -> None:
        raise RuntimeError

    monkeypatch.setattr("mailferret.query.message.render_part", boom)
    got = fetch(build(Stored(1, structure=plain(2), parts={"1": b"hi"})))
    assert got.body is None and got.body_type is None
    assert any(n.kind == "part_failed" and n.part == "1" for n in got.notes)
    assert got.headers.subject == "Hello" and got.headers.to == ("bob@example.com",)


def test_a_failed_html_parse_leaves_no_body_not_an_empty_one(
    monkeypatch: pytest.MonkeyPatch, fetch: Fetch
) -> None:
    def boom(*_: object, **__: object) -> None:
        raise RuntimeError

    monkeypatch.setattr("mailferret.content.html._extract", boom)
    page = b"<p>Visible</p>"
    got = fetch(build(Stored(1, structure=html(len(page)), parts={"1": page})))
    assert got.body is None and got.body_type is None
    assert any(n.kind == "part_failed" and n.part == "1" for n in got.notes)


def _l26(cap_mib: int) -> Limits:
    return Limits(max_command_response_bytes=cap_mib * 1024 * 1024)


def test_a_part_that_cannot_fit_the_response_total_is_noted_with_l26(fetch: Fetch) -> None:
    box = build(Stored(1, structure=plain(2), parts={"1": b"hi"}))
    got = fetch(box, limits=_l26(3))
    assert got.body is None and "L-26" in _limits(got)
    assert got.headers.subject == "Hello"
    assert not any("BODY.PEEK[1]" in line for line in box.fetch_lines)


def test_a_whole_message_that_cannot_fit_the_response_total_is_noted_with_l26(
    fetch: Fetch,
) -> None:
    raw = _raw()
    box = build(Stored(1, structure=SHORT_LEAF, raw=raw, size=len(raw)))
    got = fetch(box, limits=_l26(3))
    assert got.body is None and "L-26" in _limits(got)
    assert "unusable_structure" in _kinds(got)
    assert not any("BODY.PEEK[]" in line for line in box.fetch_lines)


def test_a_summary_that_cannot_fit_the_response_total_fails_with_l26(
    server: FakeImapServer, opener: Opener
) -> None:
    limits = _l26(2)
    box = build(Stored(1, structure=plain(2), parts={"1": b"hi"}))
    box.install(server)
    with pytest.raises(QueryError) as caught:
        get_message(opener(server, limits), "INBOX", 1, box.uidvalidity, limits=limits)
    assert caught.value.code == "limit_exceeded" and caught.value.limit == "L-26"


def test_a_spent_deadline_skips_the_body_fetch_and_keeps_the_headers(fetch: Fetch) -> None:
    box = build(Stored(1, structure=plain(5), parts={"1": b"Hello"}))
    got = fetch(box, deadline=Deadline(0.0))
    assert got.body is None
    assert got.headers.subject == "Hello"
    assert "L-13" in _limits(got)
    assert not any("BODY.PEEK[1]" in line for line in box.fetch_lines)


def test_a_spent_deadline_skips_the_whole_message_fallback(fetch: Fetch) -> None:
    raw = _raw()
    box = build(Stored(1, structure=SHORT_LEAF, raw=raw, size=len(raw)))
    got = fetch(box, deadline=Deadline(0.0))
    assert got.body is None and "unusable_structure" in _kinds(got)
    assert "L-13" in _limits(got)
    assert not any("BODY.PEEK[]" in line for line in box.fetch_lines)


def test_an_unspent_deadline_changes_nothing(fetch: Fetch) -> None:
    box = build(Stored(1, structure=plain(5), parts={"1": b"Hello"}))
    got = fetch(box, deadline=Deadline(90.0))
    assert got.body == "Hello" and got.notes == ()


def _clock_set_by_the_body_fetch(box: MessageBox, at: float) -> Deadline:
    """A 30 s deadline whose clock jumps to ``at`` when the body part is fetched."""
    now = [0.0]

    def hook(cmd: Any) -> None:
        if "BODY.PEEK[1]" in cmd.line:
            now[0] = at

    box.hook = hook
    return Deadline(30.0, lambda: now[0])


def test_a_deadline_spent_by_the_range_fetch_skips_the_whole_part_retry(fetch: Fetch) -> None:
    box = build(Stored(1, structure=plain(5), parts={"1": b"Hello"}, tight=True))
    now = [0.0]

    def hook(cmd: Any) -> None:
        if "BODY.PEEK[1]<0." in cmd.line:
            now[0] = 29.0

    box.hook = hook
    got = fetch(box, deadline=Deadline(30.0, lambda: now[0]))
    assert got.body is None
    assert "L-13" in _limits(got) and "unreadable" not in _kinds(got)
    assert {n.part for n in got.notes if n.limit == "L-13"} == {"1"}
    assert not any(line.endswith("[1])") for line in box.fetch_lines)


_PAGE = b"<p>one</p><p>two</p>"


def test_an_html_body_that_arrives_with_the_deadline_spent_is_not_converted(fetch: Fetch) -> None:
    box = build(Stored(1, structure=html(len(_PAGE)), parts={"1": _PAGE}))
    got = fetch(box, deadline=_clock_set_by_the_body_fetch(box, 29.0))
    assert got.body == "" and got.truncated
    assert "L-13" in _limits(got)
    assert {n.part for n in got.notes if n.limit == "L-13"} == {"1"}


def test_an_html_body_with_time_left_is_converted_as_before(fetch: Fetch) -> None:
    box = build(Stored(1, structure=html(len(_PAGE)), parts={"1": _PAGE}))
    got = fetch(box, deadline=_clock_set_by_the_body_fetch(box, 10.0))
    assert got.body == "one\n\ntwo" and not got.truncated and got.notes == ()


# --- forwarded messages -----------------------------------------------------------------------

_FORWARD = gen.Forwarded(gen.Multi("alternative", (gen.Leaf(), gen.Leaf("text/html"))))


def test_a_forwarded_message_lists_its_parts_and_leaves_the_body_alone(fetch: Fetch) -> None:
    structure = f'({plain(5)}{gen.forwarded_wire(_FORWARD)} "MIXED" ("BOUNDARY" "b") NIL NIL NIL)'
    box = build(Stored(1, structure=structure, parts={"1": b"Hello"}))
    got = fetch(box)
    assert got.body == "Hello" and got.body_type == "text/plain"
    assert [a.section for a in got.attachments] == ["2", "2.1", "2.2"]
    assert got.attachments_total == 3
    assert "extra_text" not in _kinds(got)
    fetched = [line for line in box.fetch_lines if "BODY.PEEK[" in line and "HEADER" not in line]
    assert len(fetched) == 1 and "BODY.PEEK[1]<0." in fetched[0]
    assert gen.NESTED_CANARY not in repr(got)


def test_a_mail_that_only_forwards_has_no_body(fetch: Fetch) -> None:
    structure = f'({gen.forwarded_wire(_FORWARD)} "MIXED" ("BOUNDARY" "b") NIL NIL NIL)'
    box = build(Stored(1, structure=structure, parts={"1.1": b"inner"}))
    got = fetch(box)
    assert got.body is None
    assert [a.section for a in got.attachments] == ["1", "1.1", "1.2"]
    assert not any("BODY.PEEK[1" in line for line in box.fetch_lines)


def test_the_fallback_lists_a_forwarded_message_like_the_structure_does(fetch: Fetch) -> None:
    raw = gen.forwarded_raw(gen.Multi("mixed", (gen.Leaf(), _FORWARD)))
    got = fetch(build(Stored(1, structure=SHORT_LEAF, raw=raw, size=len(raw))))
    assert got.body == "plain text"
    assert [a.section for a in got.attachments] == ["2", "2.1", "2.2"]
    assert gen.NESTED_CANARY not in repr(got)


def test_the_fallback_walk_stops_at_the_deadline(fetch: Fetch) -> None:
    raw = gen.forwarded_raw(gen.Multi("mixed", (gen.Leaf(), _FORWARD)))
    box = build(Stored(1, structure=SHORT_LEAF, raw=raw, size=len(raw)))
    now = [0.0]

    def hook(cmd: Any) -> None:
        if "BODY.PEEK[]" in cmd.line:
            now[0] = 29.0

    box.hook = hook
    got = fetch(box, deadline=Deadline(30.0, lambda: now[0]))
    assert got.body is None and got.attachments == ()
    assert "L-13" in _limits(got)
