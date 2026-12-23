from __future__ import annotations

import base64
import quopri
import unicodedata
from collections.abc import Callable

import pytest

from mailferret.content.extractors import DEFAULT_EXTRACTORS, extract_html, extract_text
from mailferret.content.html import html_to_text
from mailferret.content.invisible import clean_text
from mailferret.content.mime import DecodedPart, Note, PartInfo, part_bytes, walk_message
from mailferret.limits import Limits
from mailferret.query.message_text import Notes, render_part
from tests.fixtures import corpus, generators

CANARY = "MAILFERRET-CANARY"

# Hidden or reordering characters, and what attachment text must hold once they are gone.
HIDDEN = {
    "zero_width_space": chr(0x200B),
    "bidi_override": chr(0x202E),
    "bidi_isolate": chr(0x2066),
    "byte_order_mark": chr(0xFEFF),
    "tag_character": chr(0xE0041),
    "grapheme_joiner": chr(0x034F),
    "hangul_choseong_filler": chr(0x115F),
    "hangul_jungseong_filler": chr(0x1160),
    "hangul_filler": chr(0x3164),
    "halfwidth_hangul_filler": chr(0xFFA0),
    "khmer_inherent_aq": chr(0x17B4),
    "khmer_inherent_aa": chr(0x17B5),
    "braille_blank": chr(0x2800),
    "object_replacement": chr(0xFFFC),
    "variation_selector_1": chr(0xFE00),
    "variation_selector_15": chr(0xFE0E),
    "variation_selector_17": chr(0xE0100),
    "variation_selector_256": chr(0xE01EF),
}
CONTROLS = {
    "nul": chr(0x00),
    "bell": chr(0x07),
    "vertical_tab": chr(0x0B),
    "form_feed": chr(0x0C),
    "escape": chr(0x1B),
    "delete": chr(0x7F),
    "c1_next_line": chr(0x85),
    "c1_last": chr(0x9F),
}
KEPT = {
    "accents": "Café naïve Übergröße",
    "cjk": "日本語 中文 한국어",
    "emoji_presentation": "❤️ ☺️",
    "zwj_free_emoji": "\U0001f44d\U0001f3fd \U0001f1e9\U0001f1ea",
    "hangul_syllables": "안녕하세요",
    "khmer": "ខ្មែរ",
    "arabic": "مرحبا",
    "hebrew": "שלום",
    "layout": "a\tb\nc\r\nd",
}


def part(content_type: str) -> PartInfo:
    return PartInfo("2", content_type, "8bit", None, 1, charset="utf-8", disposition="attachment")


def plain(text: str) -> DecodedPart:
    return extract_text(part("text/plain"), text.encode("utf-8"))


def html(text: str) -> DecodedPart:
    return extract_text(part("text/html"), f"<p>{text}</p>".encode())


def pdf(text: str) -> DecodedPart:
    return extract_text(part("application/pdf"), generators.unicode_text_pdf(text))


Extract = Callable[[str], DecodedPart]
EXTRACTORS: dict[str, Extract] = {"text/plain": plain, "text/html": html, "application/pdf": pdf}


def kinds(result: DecodedPart) -> list[str]:
    return [n.kind for n in result.notes if n.kind != "memory_cap_unavailable"]


@pytest.fixture(params=sorted(EXTRACTORS))
def extract(request: pytest.FixtureRequest) -> Extract:
    if request.param == "application/pdf":
        request.getfixturevalue("pdf_extraction")
    extractor: Extract = EXTRACTORS[request.param]
    return extractor


@pytest.mark.parametrize("name", sorted(HIDDEN))
def test_hidden_characters_are_stripped_from_every_extractor(name: str, extract: Extract) -> None:
    result = extract(f"before{HIDDEN[name]}{CANARY}{HIDDEN[name]}after")
    assert result.text == f"before{CANARY}after"
    assert kinds(result) == ["format_stripped"]
    assert result.notes[-1].part == "2"


@pytest.mark.parametrize("name", sorted(CONTROLS))
def test_control_characters_become_spaces_in_every_extractor(name: str, extract: Extract) -> None:
    result = extract(f"before{CONTROLS[name]}after")
    assert result.text == "before after"
    assert kinds(result) == ["format_stripped"]


@pytest.mark.parametrize("name", sorted(KEPT))
def test_ordinary_text_is_untouched_and_not_noted(name: str, extract: Extract) -> None:
    if name == "layout" and extract is html:
        pytest.skip("HTML collapses layout whitespace")
    result = extract(KEPT[name])
    assert sorted(result.text or "") == sorted(KEPT[name])  # a PDF reader may reorder RTL runs
    assert kinds(result) == []
    assert plain(KEPT[name]).text == KEPT[name]


def test_every_extractor_cleans_like_the_body_text_does() -> None:
    sample = "".join(HIDDEN.values()) + "".join(CONTROLS.values()) + "ok" + "".join(KEPT.values())
    cleaned, changed = clean_text(sample)
    assert changed
    result = plain(sample)
    assert result.text == cleaned
    assert not any(unicodedata.category(c) == "Cf" for c in cleaned)


def test_a_custom_extractor_is_cleaned_too() -> None:
    def extractor(info: PartInfo, data: bytes, limits: object) -> DecodedPart:
        return DecodedPart(info.section, "aㅤb\x07c", None, False, ())

    result = extract_text(part("x/y"), b"", extractors={"x/y": extractor})
    assert result.text == "ab c"
    assert kinds(result) == ["format_stripped"]


def html_part(encoding: str = "8bit", charset: str | None = "utf-8") -> PartInfo:
    return PartInfo("2", "text/html", encoding, None, 1, charset=charset, disposition="attachment")


HIDDEN_HTML = {
    "display_none": (f'<p>shown</p><p style="display:none">{CANARY}</p>', "hidden_content_removed"),
    "script": (f"<p>shown</p><script>var a='{CANARY}'</script>", "html_structure_removed"),
    "style": (
        f"<p>shown</p><style>.a::after{{content:'{CANARY}'}}</style>",
        "html_structure_removed",
    ),
    "comment": (f"<p>shown</p><!-- {CANARY} -->", "html_comments_removed"),
}


@pytest.mark.parametrize("name", sorted(HIDDEN_HTML))
def test_html_attachment_drops_hidden_content_and_says_so(name: str) -> None:
    markup, kind = HIDDEN_HTML[name]
    result = extract_text(html_part(), markup.encode())
    assert result.text == "shown"
    assert [n.kind for n in result.notes] == [kind]
    assert result.notes[0].part == "2"


def test_html_attachment_is_in_the_registry() -> None:
    assert DEFAULT_EXTRACTORS["text/html"] is extract_html


def test_html_attachment_decodes_its_transfer_encoding_and_charset() -> None:
    data = b"<p>Gr=FC=DFe</p>"
    result = extract_text(html_part("quoted-printable", "iso-8859-1"), data)
    assert result.text == "Grüße"
    assert result.notes == ()


def test_html_attachment_with_an_unknown_encoding_is_read_raw_and_noted() -> None:
    result = extract_text(html_part("x-unknown"), b"<p>ok</p>")
    assert result.text == "ok"
    assert result.notes == (Note("unsupported", part="2"),)


def test_html_attachment_over_the_part_limit_is_cut_and_noted() -> None:
    limits = Limits(max_part_bytes=64)
    result = extract_text(html_part(), b"<p>" + b"a" * 200 + b"</p>", limits)
    assert result.truncated
    assert Note("limit_exceeded", "L-02", "2") in result.notes
    assert result.text == "a" * 61


def test_html_attachment_over_the_char_limit_is_cut_and_noted() -> None:
    limits = Limits(max_body_chars=50)
    result = extract_text(html_part(), b"<p>" + b"a" * 400 + b"</p>", limits)
    assert result.truncated
    assert result.text == "a" * 50
    assert Note("limit_exceeded", "L-03", "2") in result.notes


@pytest.mark.parametrize(
    ("encoding", "encode", "letter", "shown"),
    [("base64", base64.encodebytes, "a", 45), ("quoted-printable", quopri.encodestring, "é", 10)],
)
def test_html_attachment_over_the_part_limit_is_cut_before_decoding(
    encoding: str, encode: Callable[[bytes], bytes], letter: str, shown: int
) -> None:
    limits = Limits(max_part_bytes=64)
    encoded = encode(f"<p>{letter * 200}</p>".encode())
    assert len(encoded) > limits.max_part_bytes
    result = extract_text(html_part(encoding), encoded, limits)
    assert result.text == letter * shown
    assert result.truncated
    assert Note("limit_exceeded", "L-02", "2") in result.notes


@pytest.mark.parametrize("encode", [base64.encodebytes, quopri.encodestring])
def test_encoded_html_over_both_the_part_and_char_limits_is_cut_to_the_exact_char_limit(
    encode: Callable[[bytes], bytes],
) -> None:
    limits = Limits(max_part_bytes=400, max_body_chars=50)
    encoding = "base64" if encode is base64.encodebytes else "quoted-printable"
    encoded = encode(b"<p>" + b"a" * 2000 + b"</p>")
    assert len(encoded) > limits.max_part_bytes
    result = extract_text(html_part(encoding), encoded, limits)
    assert result.text == "a" * 50
    assert result.truncated
    assert Note("limit_exceeded", "L-02", "2") in result.notes
    assert Note("limit_exceeded", "L-03", "2") in result.notes


@pytest.mark.parametrize("encode", [base64.encodebytes, quopri.encodestring])
def test_the_decoder_never_sees_more_than_the_part_limit(
    encode: Callable[[bytes], bytes], monkeypatch: pytest.MonkeyPatch
) -> None:
    from mailferret.content import precut

    seen: list[int] = []
    real = precut.decode_transfer

    def spy(data: bytes, *args: object, **kwargs: object) -> bytes | None:
        seen.append(len(data))
        return real(data, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(precut, "decode_transfer", spy)
    limits = Limits(max_part_bytes=400)
    encoding = "base64" if encode is base64.encodebytes else "quoted-printable"
    extract_text(html_part(encoding), encode(b"<p>" + b"a" * 2000 + b"</p>"), limits)
    assert seen == [limits.max_part_bytes]


def test_html_attachment_over_the_attachment_limit_is_refused() -> None:
    limits = Limits(max_attachment_bytes=16)
    result = extract_text(html_part(), b"<p>" + b"a" * 64 + b"</p>", limits)
    assert result.text is None
    assert result.notes == (Note("limit_exceeded", "L-08", "2"),)


def test_html_nesting_over_the_limit_is_noted() -> None:
    deep = b"<div>" * 600 + b"x" + b"</div>" * 600
    result = extract_text(html_part(), deep)
    assert "html_nesting_limit" in kinds(result)
    assert result.truncated


def test_html_parse_failure_yields_no_text_and_a_failed_note(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom(
        source: str,
        budget: int,
        nul: bool = False,
        expired: object = None,
        original: object = None,
    ) -> object:
        raise RuntimeError("parser")

    monkeypatch.setattr("mailferret.content.html._extract", boom)
    result = extract_text(html_part(), b"<p>x</p>")
    assert result.text is None
    assert result.notes == (Note("part_failed", part="2"),)


def test_a_failing_html_extractor_is_isolated(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*args: object, **kwargs: object) -> object:
        raise RuntimeError("converter")

    monkeypatch.setattr("mailferret.content.extractors.html_to_text", boom)
    result = extract_text(html_part(), b"<p>x</p>")
    assert result.text is None
    assert result.notes == (Note("part_failed", part="2"),)


def fixture_html_parts() -> list[tuple[str, PartInfo, bytes]]:
    found = []
    for fixture in corpus.committed():
        tree = walk_message(fixture.raw)
        for info in tree.parts:
            if info.content_type == "text/html":
                found.append(
                    (f"{fixture.name}:{info.section}", info, part_bytes(fixture.raw, info))
                )
    return found


SNIPPETS = {
    "newsletter": b"<html><body><h1>Hello</h1><p>Your <b>order</b> shipped.</p>"
    b'<a href="https://example.com/t">Track</a><ul><li>one</li><li>two</li></ul></body></html>',
    "table": b"<table><tr><td>a</td><td>b</td></tr><tr><td>c</td><td>d</td></tr></table>",
    "entities": b"<p>Fish &amp; chips &lt;3 caf&eacute; &#x1F600;</p>",
    "styled": b'<p style="color:#333">dark</p><p style="color:#fff;background:#fff">light</p>',
    "comment_script": b"<!-- c --><script>x()</script><p>text</p>",
    "empty": b"",
    "plain_text_only": b"just words, no markup",
}


def equivalence_cases() -> list[tuple[str, PartInfo, bytes]]:
    snippets = [(name, html_part(), data) for name, data in SNIPPETS.items()]
    base64 = (b"PHA+aGVsbG88L3A+", "base64")
    snippets.append(("base64", html_part(base64[1]), base64[0]))
    return [*fixture_html_parts(), *snippets]


@pytest.mark.parametrize("case", equivalence_cases(), ids=lambda c: c[0])
def test_the_registry_shows_what_the_query_layer_shows(case: tuple[str, PartInfo, bytes]) -> None:
    _, info, data = case
    limits = Limits()
    notes = Notes()
    rendered = render_part(
        info, data, partial=False, max_chars=limits.max_body_chars, limits=limits, notes=notes
    )
    result = extract_text(info, data, limits)
    assert result.text == rendered.text
    assert result.truncated == rendered.truncated
    assert [(n.kind, n.limit, n.part) for n in result.notes] == [
        (n.kind, n.limit, n.part) for n in notes.items
    ]


def test_the_corpus_has_html_parts() -> None:
    assert fixture_html_parts()


def test_html_attachment_matches_the_converter_on_hostile_markup() -> None:
    data = corpus_hostile_html()
    direct = html_to_text(data, "utf-8")
    result = extract_text(html_part(), data)
    assert result.text == direct.text
    assert result.text is not None and CANARY not in result.text


def corpus_hostile_html() -> bytes:
    return (
        f'<p>a</p><div style="display:none">{CANARY}</div>'
        f'<span style="font-size:0">{CANARY}</span>{chr(0x200B)}<!-- {CANARY} -->'
    ).encode()


@pytest.mark.usefixtures("pdf_extraction")
def test_parts_inside_a_forwarded_message_go_through_the_same_extractors() -> None:
    pdf = base64.encodebytes(generators.unicode_text_pdf("forwarded figures"))
    inner = (
        b"Subject: inner\r\n"
        b'Content-Type: multipart/mixed; boundary="c"\r\n\r\n'
        b"--c\r\nContent-Type: text/plain; charset=utf-8\r\n\r\nforwarded\xe2\x80\x8b note\r\n"
        b'--c\r\nContent-Type: application/pdf\r\nContent-Disposition: attachment; filename="f.pdf"'
        b"\r\nContent-Transfer-Encoding: base64\r\n\r\n" + pdf + b"\r\n--c--\r\n"
    )
    raw = (
        b'Content-Type: multipart/mixed; boundary="b"\r\n\r\n'
        b"--b\r\nContent-Type: text/plain\r\n\r\nbody\r\n"
        b"--b\r\nContent-Type: message/rfc822\r\n\r\n" + inner + b"\r\n--b--\r\n"
    )
    nested = {p.content_type: p for p in walk_message(raw).parts if p.nested}
    text = extract_text(nested["text/plain"], part_bytes(raw, nested["text/plain"]))
    assert nested["text/plain"].section == "2.1"
    assert text.text == "forwarded note"
    assert Note("format_stripped", None, "2.1") in text.notes
    found = extract_text(nested["application/pdf"], part_bytes(raw, nested["application/pdf"]))
    assert nested["application/pdf"].section == "2.2"
    assert found.text is not None and "forwarded figures" in found.text
