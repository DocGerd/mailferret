"""``list_attachments`` and ``get_attachment_text``: sizes before download, sections, extraction
and the read-only wire (T-05, T-06, T-08, T-09)."""

from __future__ import annotations

import base64
import quopri
import tracemalloc
from collections.abc import Callable
from typing import Any

import pytest

from mailferret.content.extractors import DEFAULT_EXTRACTORS
from mailferret.content.mime import DecodedPart, PartInfo
from mailferret.content.mime import Note as ContentNote
from mailferret.imap import LimitBreach
from mailferret.limits import Limits
from mailferret.query import (
    AttachmentList,
    AttachmentText,
    Deadline,
    QueryError,
    get_attachment_text,
    get_message,
    list_attachments,
)
from tests.fixtures import generators
from tests.fixtures import mime_generators as gen
from tests.support.imap_fake import FakeImapServer
from tests.unit.query.conftest import Opener
from tests.unit.query.message_box import MessageBox, Stored, build, plain, wire

BODY = plain(5)


def leaf(
    kind: str,
    size: int,
    name: str | None = "a.pdf",
    encoding: str = "BASE64",
    disposition: str | None = "ATTACHMENT",
) -> str:
    maintype, _, subtype = kind.partition("/")
    params = f'("NAME" "{name}")' if name and maintype != "text" else "NIL"
    if maintype == "text":
        params = '("CHARSET" "UTF-8")'
    disp = f'("{disposition}" ("FILENAME" "{name}"))' if disposition and name else "NIL"
    lines = " 1" if maintype == "text" else ""
    tail = f"{lines} NIL {disp} NIL NIL" if maintype == "text" else f" NIL {disp} NIL NIL"
    return f'("{maintype.upper()}" "{subtype.upper()}" {params} NIL NIL "{encoding}" {size}{tail})'


def mixed(*parts: str) -> str:
    return f'({BODY}{"".join(parts)} "MIXED" ("BOUNDARY" "b") NIL NIL NIL)'


def stored(structure: str, parts: dict[str, bytes] | None = None, **kw: Any) -> Stored:
    return Stored(1, structure=structure, parts=parts or {}, **kw)


def b64(data: bytes) -> bytes:
    return base64.encodebytes(data)


def kinds(result: AttachmentList | AttachmentText) -> set[str]:
    return {n.kind for n in result.notes}


def limits_of(result: AttachmentList | AttachmentText) -> set[str | None]:
    return {n.limit for n in result.notes if n.kind == "limit_exceeded"}


def part_fetches(box: MessageBox) -> list[str]:
    return [line for line in box.fetch_lines if "BODY.PEEK[" in line]


def assert_read_only(server: FakeImapServer, box: MessageBox) -> None:
    for command in server.commands:
        assert command.verb in {"CAPABILITY", "LOGIN", "LIST", "EXAMINE", "UID", "LOGOUT", "NOOP"}
        assert command.verb != "UID" or command.sub == "FETCH"
    for line in box.fetch_lines:
        assert "BODY[" not in line and "RFC822 " not in line + " " and "STORE" not in line


ListRun = Callable[..., AttachmentList]
TextRun = Callable[..., AttachmentText]


@pytest.fixture
def listing(server: FakeImapServer, opener: Opener) -> ListRun:
    def run(
        box: MessageBox,
        uid: int = 1,
        limits: Limits | None = None,
        deadline: Deadline | None = None,
    ) -> AttachmentList:
        box.install(server)
        return list_attachments(
            opener(server, limits), "INBOX", uid, box.uidvalidity, limits, deadline
        )

    return run


@pytest.fixture
def text_of(server: FakeImapServer, opener: Opener) -> TextRun:
    def run(
        box: MessageBox,
        section: str = "2",
        limits: Limits | None = None,
        uid: int = 1,
        **kw: Any,
    ) -> AttachmentText:
        box.install(server)
        session = opener(server, limits)
        return get_attachment_text(session, "INBOX", uid, box.uidvalidity, section, limits, **kw)

    return run


def test_attachments_are_listed_from_the_structure_alone(
    server: FakeImapServer, listing: ListRun
) -> None:
    box = build(stored(mixed(leaf("application/pdf", 100))))
    got = listing(box)
    assert [(a.section, a.content_type, a.size, a.filename) for a in got.items] == [
        ("2", "application/pdf", 100, "a.pdf")
    ]
    assert got.total == 1 and not got.truncated and got.notes == ()
    assert got.items[0].disposition == "attachment"
    assert part_fetches(box) == []
    assert_read_only(server, box)


def test_a_message_without_attachments_lists_none(listing: ListRun) -> None:
    got = listing(build(stored(BODY)))
    assert got.items == () and got.total == 0 and not got.truncated


def test_the_listing_is_cut_at_l18_and_names_it(listing: ListRun) -> None:
    box = build(stored(mixed(*[leaf("application/pdf", 10, f"f{i}.pdf") for i in range(30)])))
    got = listing(box, limits=Limits(max_attachments_listed=10))
    assert len(got.items) == 10 and got.total == 30 and got.truncated
    assert "L-18" in limits_of(got)


def test_sections_match_what_get_message_lists(server: FakeImapServer, opener: Opener) -> None:
    pair = mixed(leaf("application/pdf", 10, "a.pdf"), leaf("image/png", 20, "b.png"))
    box = build(stored(pair, {"1": b"Hello"}))
    box.install(server)
    session = opener(server)
    message = get_message(session, "INBOX", 1, box.uidvalidity)
    got = list_attachments(session, "INBOX", 1, box.uidvalidity)
    assert got.items == message.attachments and got.total == message.attachments_total


def _encoded(name: str) -> str:
    return "=?utf-8?b?" + base64.b64encode(name.encode()).decode() + "?="


@pytest.mark.parametrize(
    ("declared", "shown"),
    [
        ("../../etc/passwd", "passwd"),
        ("..\\..\\boot.ini", "boot.ini"),
        (_encoded("invoice‮gpj.exe"), "invoicegpj.exe"),
        (_encoded("a​b⁦c.txt"), "abc.txt"),
        ("....", None),
    ],
)
def test_a_filename_is_shown_as_a_bare_name_without_hidden_characters(
    listing: ListRun, declared: str, shown: str | None
) -> None:
    got = listing(build(stored(mixed(leaf("application/octet-stream", 10, declared)))))
    assert [a.filename for a in got.items] == [shown]


def test_get_message_shows_the_same_bare_filename(server: FakeImapServer, opener: Opener) -> None:
    box = build(stored(mixed(leaf("application/pdf", 10, "../../etc/passwd")), {"1": b"Hello"}))
    box.install(server)
    got = get_message(opener(server), "INBOX", 1, box.uidvalidity)
    assert [a.filename for a in got.attachments] == ["passwd"]
    assert any(n.kind == "malformed" and n.part == "2" for n in got.notes)


def test_an_unusable_structure_lists_nothing_and_says_so(
    server: FakeImapServer, listing: ListRun
) -> None:
    box = build(stored("(((("))
    got = listing(box)
    assert got.items == () and got.truncated and "unusable_structure" in kinds(got)


def test_a_wide_structure_is_bounded_by_l07(listing: ListRun) -> None:
    box = build(stored(mixed(*[leaf("application/pdf", 1, f"f{i}.pdf") for i in range(400)])))
    got = listing(box)
    assert len(got.items) <= Limits().max_mime_parts
    assert "L-07" in limits_of(got)


def test_a_missing_message_is_not_found(server: FakeImapServer, opener: Opener) -> None:
    box = build(stored(BODY))
    box.install(server)
    with pytest.raises(QueryError) as caught:
        list_attachments(opener(server), "INBOX", 9, box.uidvalidity)
    assert caught.value.code == "not_found"


def test_a_changed_uidvalidity_is_refused_before_any_fetch(
    server: FakeImapServer, opener: Opener
) -> None:
    box = build(stored(mixed(leaf("application/pdf", 10))), uidvalidity=7)
    box.install(server)
    session = opener(server)
    with pytest.raises(QueryError) as caught:
        list_attachments(session, "INBOX", 1, 8)
    assert caught.value.code == "invalid_input" and box.fetch_lines == []
    with pytest.raises(QueryError) as caught:
        get_attachment_text(session, "INBOX", 1, 8, "2")
    assert caught.value.code == "invalid_input" and box.fetch_lines == []


@pytest.mark.parametrize(("uid", "validity"), [(0, 7), (2**32, 7), (1, 0), (True, 7)])
def test_bad_message_inputs_are_refused_before_any_command(
    server: FakeImapServer, opener: Opener, uid: Any, validity: Any
) -> None:
    box = build(stored(mixed(leaf("application/pdf", 10))))
    box.install(server)
    session = opener(server)
    before = len(server.commands)
    for call in (
        lambda: list_attachments(session, "INBOX", uid, validity),
        lambda: get_attachment_text(session, "INBOX", uid, validity, "2"),
    ):
        with pytest.raises(QueryError) as caught:
            call()
        assert caught.value.code == "invalid_input"
    assert len(server.commands) == before


# --- text ---------------------------------------------------------------------------------


@pytest.mark.usefixtures("pdf_extraction")
def test_a_pdf_is_read_in_the_worker_by_one_peek_of_its_part(
    server: FakeImapServer, text_of: TextRun
) -> None:
    pdf = generators.plain_pdf(text="Quarterly figures")
    box = build(stored(mixed(leaf("application/pdf", 9000)), {"2": b64(pdf)}))
    got = text_of(box)
    assert got.text is not None and "Quarterly figures" in got.text
    assert not got.truncated and got.attachment.filename == "a.pdf"
    assert got.attachment.section == "2"
    (fetch,) = part_fetches(box)
    assert f"BODY.PEEK[2]<0.{Limits().max_attachment_bytes}>" in fetch
    assert_read_only(server, box)


@pytest.mark.usefixtures("pdf_extraction")
def test_format_controls_in_pdf_text_are_removed_and_noted(text_of: TextRun) -> None:
    pdf = generators.format_control_pdf()
    got = text_of(build(stored(mixed(leaf("application/pdf", 9000)), {"2": b64(pdf)})))
    assert got.text is not None and "‮" not in got.text and "​" not in got.text
    assert "format_stripped" in kinds(got)


def test_a_pdf_that_is_not_one_gives_no_text_and_a_note(text_of: TextRun) -> None:
    box = build(stored(mixed(leaf("application/pdf", 100)), {"2": b64(b"%PDF-1.4 not really")}))
    got = text_of(box)
    assert got.text is None and got.notes and got.attachment.filename == "a.pdf"


def test_a_text_attachment_is_decoded_and_cleaned(text_of: TextRun) -> None:
    body = "Grüße​ aus München".encode()
    box = build(stored(mixed(leaf("text/plain", len(body), "n.txt", "7BIT")), {"2": body}))
    got = text_of(box)
    assert got.text == "Grüße aus München" and not got.truncated
    assert "format_stripped" in kinds(got)


def test_an_html_attachment_loses_its_hidden_content(text_of: TextRun) -> None:
    page = b"<p>Shown</p><div style='display:none'>CANARY-HIDDEN</div><!-- CANARY-C -->"
    box = build(stored(mixed(leaf("text/html", len(page), "p.html", "7BIT")), {"2": page}))
    got = text_of(box)
    assert got.text is not None and "Shown" in got.text and "CANARY" not in got.text
    assert "hidden_content_removed" in kinds(got)


def test_an_html_attachment_reports_every_kind_of_removed_content(text_of: TextRun) -> None:
    page = (
        b"<p>Shown</p><div style='display:none'>CANARY-HIDDEN</div>"
        b"<script>CANARY-SCRIPT</script><!-- CANARY-C -->"
    )
    box = build(stored(mixed(leaf("text/html", len(page), "p.html", "7BIT")), {"2": page}))
    got = text_of(box)
    assert got.text == "Shown"
    assert {"hidden_content_removed", "html_structure_removed", "html_comments_removed"} <= kinds(
        got
    )
    assert "unsupported" not in kinds(got)


def encode_qp(data: bytes) -> bytes:
    return quopri.encodestring(data)


@pytest.mark.parametrize(
    ("encoding", "encode", "letter", "shown"),
    [("BASE64", b64, "a", 45), ("QUOTED-PRINTABLE", encode_qp, "é", 10)],
)
def test_an_encoded_html_attachment_over_l02_is_cut_before_decoding(
    text_of: TextRun, encoding: str, encode: Callable[[bytes], bytes], letter: str, shown: int
) -> None:
    encoded = encode(f"<p>{letter * 200}</p>".encode())
    limits = Limits(max_part_bytes=64)
    assert len(encoded) > limits.max_part_bytes
    box = build(stored(mixed(leaf("text/html", len(encoded), "p.html", encoding)), {"2": encoded}))
    got = text_of(box, limits=limits)
    assert got.text == letter * shown and got.truncated
    assert limits_of(got) == {"L-02"}


def test_a_registry_without_html_does_not_download_an_html_attachment(text_of: TextRun) -> None:
    box = build(stored(mixed(leaf("text/html", 8, "p.html", "7BIT")), {"2": b"<p>x</p>"}))
    got = text_of(box, extractors={"application/pdf": DEFAULT_EXTRACTORS["application/pdf"]})
    assert got.text is None and "unsupported" in kinds(got)
    assert part_fetches(box) == []


def test_text_is_cut_at_max_chars_and_l03(text_of: TextRun) -> None:
    body = b"word " * 100
    box = build(stored(mixed(leaf("text/plain", len(body), "n.txt", "7BIT")), {"2": body}))
    got = text_of(box, max_chars=50)
    assert got.text is not None and len(got.text) == 50 and got.truncated
    assert "L-03" in limits_of(got)
    big = text_of(box, max_chars=10**9, limits=Limits(max_body_chars=20))
    assert big.text is not None and len(big.text) == 20


def test_an_html_attachment_is_cut_at_max_chars_and_l03(text_of: TextRun) -> None:
    page = b"<p>" + b"word " * 100 + b"</p>"
    box = build(stored(mixed(leaf("text/html", len(page), "p.html", "7BIT")), {"2": page}))
    got = text_of(box, max_chars=50)
    assert got.text is not None and len(got.text) == 50 and got.truncated
    assert "L-03" in limits_of(got)


def test_a_type_without_an_extractor_is_not_downloaded(text_of: TextRun) -> None:
    box = build(stored(mixed(leaf("image/png", 100, "b.png")), {"2": b"\x89PNG"}))
    got = text_of(box)
    assert got.text is None and "unsupported" in kinds(got)
    assert part_fetches(box) == []


def test_a_declared_size_over_l08_is_refused_without_a_download(text_of: TextRun) -> None:
    limits = Limits(max_attachment_bytes=1000)
    box = build(stored(mixed(leaf("application/pdf", 1001)), {"2": b64(generators.plain_pdf())}))
    got = text_of(box, limits=limits)
    assert got.text is None and "L-08" in limits_of(got)
    assert part_fetches(box) == []


def test_a_declared_size_at_l08_is_fetched(text_of: TextRun) -> None:
    data = b"x" * 1000
    limits = Limits(max_attachment_bytes=1000)
    box = build(stored(mixed(leaf("text/plain", 1000, "n.txt", "7BIT")), {"2": data}))
    got = text_of(box, limits=limits)
    assert got.text == "x" * 1000 and "L-08" not in limits_of(got)


def test_a_part_that_fills_the_cap_without_being_declared_so_is_over_l08(
    text_of: TextRun,
) -> None:
    limits = Limits(max_attachment_bytes=1000)
    box = build(stored(mixed(leaf("text/plain", 100, "n.txt", "7BIT")), {"2": b"x" * 5000}))
    got = text_of(box, limits=limits)
    assert got.text is None and "L-08" in limits_of(got)


def test_a_lying_size_cannot_pull_more_than_l08(server: FakeImapServer, opener: Opener) -> None:
    limits = Limits(max_attachment_bytes=1000)
    box = build(
        stored(
            mixed(leaf("text/plain", 100, "n.txt", "7BIT")),
            {"2": b"x" * 100_000},
            ignore_range=True,
        )
    )
    box.install(server)
    with pytest.raises(LimitBreach):
        get_attachment_text(opener(server, limits), "INBOX", 1, box.uidvalidity, "2", limits)


def test_a_range_answer_imapclient_cannot_read_is_asked_again_whole(text_of: TextRun) -> None:
    body = b"tight answer"
    box = build(
        stored(mixed(leaf("text/plain", len(body), "n.txt", "7BIT")), {"2": body}, tight=True)
    )
    got = text_of(box)
    assert got.text == "tight answer"
    assert any("BODY.PEEK[2]<" not in line and "BODY.PEEK[2]" in line for line in box.fetch_lines)


MALFORMED = ["", "0", "-1", "1.", ".1", "1..2", "1.0", "01", "a", "1 BODY[]", "1)", " 2", "2\n"]
MALFORMED += ["1]\r\nA STORE", "1." * 17 + "1", "9" * 7, "\u0662"]


@pytest.mark.parametrize("section", MALFORMED)
def test_a_malformed_section_is_refused_before_any_command(
    server: FakeImapServer, opener: Opener, section: str
) -> None:
    box = build(stored(mixed(leaf("application/pdf", 10))))
    box.install(server)
    session = opener(server)
    before = len(server.commands)
    with pytest.raises(QueryError) as caught:
        get_attachment_text(session, "INBOX", 1, box.uidvalidity, section)
    assert caught.value.code == "invalid_input" and len(server.commands) == before


def test_a_non_string_section_is_refused(server: FakeImapServer, opener: Opener) -> None:
    box = build(stored(mixed(leaf("application/pdf", 10))))
    box.install(server)
    with pytest.raises(QueryError) as caught:
        get_attachment_text(opener(server), "INBOX", 1, box.uidvalidity, 2)  # type: ignore[arg-type]
    assert caught.value.code == "invalid_input"


@pytest.mark.parametrize("section", ["1", "3", "2.1", "99"])
def test_a_section_that_is_not_an_attachment_is_not_found_and_not_fetched(
    text_of: TextRun, section: str
) -> None:
    box = build(stored(mixed(leaf("application/pdf", 10)), {"1": b"Hello", "2": b"x"}))
    with pytest.raises(QueryError) as caught:
        text_of(box, section)
    assert caught.value.code == "not_found"
    assert part_fetches(box) == []


@pytest.mark.parametrize("max_chars", [0, -1, True, 1.5, "5"])
def test_a_bad_max_chars_is_refused(text_of: TextRun, max_chars: Any) -> None:
    box = build(stored(mixed(leaf("application/pdf", 10))))
    with pytest.raises(QueryError) as caught:
        text_of(box, max_chars=max_chars)
    assert caught.value.code == "invalid_input" and box.fetch_lines == []


def test_a_structure_that_cannot_be_read_is_a_server_error(text_of: TextRun) -> None:
    with pytest.raises(QueryError) as caught:
        text_of(build(stored("((((")))
    assert caught.value.code == "server_error"


def test_a_failing_extractor_costs_only_that_text(text_of: TextRun) -> None:
    def explode(part: PartInfo, data: bytes, limits: Limits) -> DecodedPart:
        raise RuntimeError("hostile bytes")

    box = build(stored(mixed(leaf("application/pdf", 100)), {"2": b64(b"%PDF")}))
    got = text_of(box, extractors={**DEFAULT_EXTRACTORS, "application/pdf": explode})
    assert got.text is None and "part_failed" in kinds(got)
    assert got.attachment.filename == "a.pdf"


def test_a_failing_html_render_costs_only_that_text(
    text_of: TextRun, monkeypatch: pytest.MonkeyPatch
) -> None:
    def explode(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("hostile bytes")

    monkeypatch.setattr("mailferret.content.extractors.html_to_text", explode)
    box = build(stored(mixed(leaf("text/html", 10, "p.html", "7BIT")), {"2": b"<p>x</p>"}))
    got = text_of(box)
    assert got.text is None and "part_failed" in kinds(got)


def test_an_expired_deadline_stops_before_the_download(text_of: TextRun) -> None:
    box = build(stored(mixed(leaf("application/pdf", 100)), {"2": b64(generators.plain_pdf())}))
    got = text_of(box, deadline=Deadline(0.0))
    assert got.text is None and "L-13" in limits_of(got)
    assert part_fetches(box) == []


def _clock_set_by_the_part_fetch(box: MessageBox, at: float) -> Deadline:
    """A 30 s deadline whose clock jumps to ``at`` when the part is fetched."""
    now = [0.0]

    def hook(cmd: Any) -> None:
        if "BODY.PEEK[2]" in cmd.line:
            now[0] = at

    box.hook = hook
    return Deadline(30.0, lambda: now[0])


@pytest.mark.parametrize(("at", "allowed"), [(0.0, 20), (24.9, 5), (10.0, 20)])
def test_the_worker_gets_no_more_time_than_the_call_has_left(
    text_of: TextRun, at: float, allowed: int
) -> None:
    seen: list[int] = []

    def record(part: PartInfo, data: bytes, limits: Limits) -> DecodedPart:
        seen.append(limits.pdf_worker_seconds)
        return DecodedPart(part.section, "text", None, False, ())

    box = build(stored(mixed(leaf("application/pdf", 100)), {"2": b64(b"%PDF")}))
    deadline = _clock_set_by_the_part_fetch(box, at)
    got = text_of(
        box, deadline=deadline, extractors={**DEFAULT_EXTRACTORS, "application/pdf": record}
    )
    assert seen == [allowed] and got.text == "text"


def test_a_part_that_arrives_with_under_a_second_left_is_not_extracted(text_of: TextRun) -> None:
    def never(part: PartInfo, data: bytes, limits: Limits) -> DecodedPart:
        raise AssertionError("started")

    box = build(stored(mixed(leaf("application/pdf", 100)), {"2": b64(b"%PDF")}))
    deadline = _clock_set_by_the_part_fetch(box, 29.5)
    got = text_of(
        box, deadline=deadline, extractors={**DEFAULT_EXTRACTORS, "application/pdf": never}
    )
    assert got.text is None and "L-13" in limits_of(got) and "part_failed" not in kinds(got)
    assert got.attachment.filename == "a.pdf"


def test_a_part_that_cannot_fit_the_response_total_is_not_asked_for(text_of: TextRun) -> None:
    limits = Limits(max_command_response_bytes=3 * 1024 * 1024)
    box = build(stored(mixed(leaf("text/plain", 10, "n.txt", "7BIT")), {"2": b"x" * 10}))
    got = text_of(box, limits=limits)
    assert got.text is None and "L-26" in limits_of(got)
    assert part_fetches(box) == []


@pytest.mark.parametrize("count", [300, 10_000])
def test_a_wide_structure_is_listed_within_l07_and_a_memory_budget(
    listing: ListRun, count: int
) -> None:
    box = build(stored(wire(gen.wide_bodystructure(count)), {"1": b"x"}))
    tracemalloc.start()
    try:
        try:
            got = listing(box)
        except LimitBreach:
            return
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 64 * 1024 * 1024
    assert len(got.items) <= Limits().max_attachments_listed and len(got.notes) <= 8
    assert "L-07" in limits_of(got) or "unusable_structure" in kinds(got)


@pytest.mark.parametrize("depth", [20, 1000])
def test_a_deep_structure_is_bounded_by_l06(listing: ListRun, depth: int) -> None:
    inner = '("TEXT" "PLAIN" ("CHARSET" "UTF-8") NIL NIL "7BIT" 1 1 NIL NIL NIL NIL)'
    structure = "(" * depth + inner + ' "MIXED" ("BOUNDARY" "b") NIL NIL NIL)' * depth
    got = listing(build(stored(structure, {"1": b"x"})))
    assert "L-06" in limits_of(got) or "unusable_structure" in kinds(got)


def test_a_deep_structure_gives_no_text_and_no_part_fetch(text_of: TextRun) -> None:
    inner = '("TEXT" "PLAIN" ("CHARSET" "UTF-8") NIL NIL "7BIT" 1 1 NIL NIL NIL NIL)'
    structure = "(" * 1000 + inner + ' "MIXED" ("BOUNDARY" "b") NIL NIL NIL)' * 1000
    box = build(stored(structure, {"1": b"x"}))
    with pytest.raises(QueryError):
        text_of(box)
    assert part_fetches(box) == []


def test_a_declared_2_gib_attachment_is_refused_without_a_download(text_of: TextRun) -> None:
    box = build(stored(wire(gen.declared_size_bodystructure(2**31)), {"1": b"x", "2": b"x"}))
    got = text_of(box, "2")
    assert got.text is None and "L-08" in limits_of(got)
    assert part_fetches(box) == []


def test_a_section_deeper_than_l06_is_refused(server: FakeImapServer, opener: Opener) -> None:
    box = build(stored(mixed(leaf("application/pdf", 10))))
    box.install(server)
    limits = Limits(max_mime_depth=2)
    session = opener(server, limits)
    with pytest.raises(QueryError) as caught:
        get_attachment_text(session, "INBOX", 1, box.uidvalidity, "1.1.1", limits)
    assert caught.value.code == "invalid_input"


def test_the_worker_note_that_a_memory_cap_is_missing_reaches_the_result() -> None:
    from mailferret.query.message_text import content_note

    assert content_note(ContentNote("memory_cap_unavailable")).kind == "memory_cap_unavailable"


def test_a_spent_deadline_lists_nothing_and_says_so(listing: ListRun) -> None:
    box = build(stored(mixed(leaf("application/pdf", 100))))
    got = listing(box, deadline=Deadline(0.0))
    assert got.items == () and got.truncated
    assert "L-13" in limits_of(got)
    assert not any("BODYSTRUCTURE" in line for line in box.fetch_lines)


def test_an_unspent_deadline_lists_as_before(listing: ListRun) -> None:
    box = build(stored(mixed(leaf("application/pdf", 100))))
    got = listing(box, deadline=Deadline(90.0))
    assert len(got.items) == 1 and got.notes == ()


def test_an_html_attachment_that_arrives_with_the_deadline_spent_is_not_converted(
    text_of: TextRun,
) -> None:
    box = build(
        stored(mixed(leaf("text/html", 20, "p.html", "7BIT")), {"2": b"<p>one</p><p>two</p>"})
    )
    got = text_of(box, deadline=_clock_set_by_the_part_fetch(box, 29.0))
    assert got.text == "" and got.truncated
    assert "L-13" in limits_of(got) and "part_failed" not in kinds(got)


def test_an_html_attachment_with_time_left_is_converted_as_before(text_of: TextRun) -> None:
    box = build(
        stored(mixed(leaf("text/html", 20, "p.html", "7BIT")), {"2": b"<p>one</p><p>two</p>"})
    )
    got = text_of(box, deadline=_clock_set_by_the_part_fetch(box, 10.0))
    assert got.text == "one\n\ntwo" and not got.truncated and got.notes == ()


# --- forwarded messages -----------------------------------------------------------------------

_FORWARD = gen.Forwarded(gen.Multi("mixed", (gen.Leaf(), gen.Leaf("application/pdf"))))
_TWO_LEVELS = gen.Forwarded(
    gen.Multi(
        "mixed",
        (
            gen.Leaf(),
            gen.Forwarded(gen.Multi("mixed", (gen.Leaf("text/html"), gen.Leaf("image/png")))),
        ),
    )
)


def forwarded(*models: gen.Model) -> str:
    return mixed(*[gen.forwarded_wire(m) for m in models])


def test_attachments_inside_a_forwarded_message_are_listed(listing: ListRun) -> None:
    box = build(stored(forwarded(_FORWARD)))
    got = listing(box)
    assert [(a.section, a.content_type) for a in got.items] == [
        ("2", "message/rfc822"),
        ("2.1", "text/plain"),
        ("2.2", "application/pdf"),
    ]
    assert got.items[2].filename == "a.pdf"
    assert got.total == 3 and got.notes == ()
    assert part_fetches(box) == []
    assert gen.NESTED_CANARY not in repr(got)


@pytest.mark.usefixtures("pdf_extraction")
def test_a_pdf_inside_a_forwarded_message_is_read_by_its_nested_section(
    server: FakeImapServer, text_of: TextRun
) -> None:
    pdf = generators.plain_pdf(text="Forwarded figures")
    box = build(stored(forwarded(_FORWARD), {"2.2": b64(pdf)}))
    got = text_of(box, "2.2")
    assert got.text is not None and "Forwarded figures" in got.text
    assert got.attachment.section == "2.2" and got.attachment.filename == "a.pdf"
    (fetch,) = part_fetches(box)
    assert f"BODY.PEEK[2.2]<0.{Limits().max_attachment_bytes}>" in fetch
    assert_read_only(server, box)


def test_a_text_part_inside_a_forwarded_message_is_an_attachment(text_of: TextRun) -> None:
    box = build(stored(forwarded(_FORWARD), {"2.1": "Grüße".encode()}))
    got = text_of(box, "2.1")
    assert got.text == "Grüße" and got.attachment.content_type == "text/plain"


def test_a_part_two_forwards_deep_is_read_by_its_full_section(text_of: TextRun) -> None:
    page = b"<p>Deep</p><div style='display:none'>CANARY-HIDDEN</div>"
    box = build(stored(forwarded(_TWO_LEVELS), {"2.2.1": page}))
    got = text_of(box, "2.2.1")
    assert got.text == "Deep" and "hidden_content_removed" in kinds(got)
    (fetch,) = part_fetches(box)
    assert "BODY.PEEK[2.2.1]<0." in fetch


@pytest.mark.parametrize("encoding", ["base64", "quoted-printable"])
def test_a_transfer_encoded_forward_is_not_descended(text_of: TextRun, encoding: str) -> None:
    model = gen.Forwarded(gen.Multi("mixed", (gen.Leaf(), gen.Leaf("application/pdf"))), encoding)
    box = build(stored(forwarded(model), {"2.2": b"x"}))
    with pytest.raises(QueryError) as caught:
        text_of(box, "2.2")
    assert caught.value.code == "not_found"
    assert part_fetches(box) == []


def test_the_forwarded_message_itself_has_no_text(text_of: TextRun) -> None:
    box = build(stored(forwarded(_FORWARD), {"2": b"x"}))
    got = text_of(box, "2")
    assert got.text is None and "unsupported" in kinds(got)
    assert part_fetches(box) == []
