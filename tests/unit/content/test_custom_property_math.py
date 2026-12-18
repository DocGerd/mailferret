"""A custom property substituted into math is checked as the math is (T-04, #369)."""

from __future__ import annotations

import re
from typing import Any

import pytest

from mailferret.content import html as html_module
from mailferret.content.css import (
    has_unmarked_controls,
    mark_controls_in_math,
    parse_declarations,
    read_invalid_references,
)
from mailferret.content.html import NOTE_PARSE_FAILED, html_to_text
from tests.fixtures import corpus
from tests.unit.content.timing import assert_scales_linearly

_FFFD = "\ufffd"
_PAGE = '<div style="font-size:2px;{parent}"><p style="{own}font-size:{size}">{canary}</p></div>'
_ROUTES = {
    "own": ("", "--a:{v};", "calc(var(--a))"),
    "ancestor": ("--a:{v}", "", "calc(var(--a))"),
    "chain": ("--a:{v};--b:var(--a)", "", "calc(var(--b))"),
    "fallback": ("--a:{v}", "", "calc(var(--m,var(--a)))"),
    "min": ("--a:{v}", "", "min(30px,var(--a))"),
    "clamp": ("--a:{v}", "", "clamp(16px,var(--a),24px)"),
    "sum": ("--a:{v}", "", "calc(var(--a) + 2px)"),
    "min_sum": ("--a:{v}", "", "min(30px,var(--a) + 2px)"),
    "between": ("--a:{v}", "", "calc(20px var(--a) 2px)"),
}


def _page(route: str, value: str) -> str:
    parent, own, size = _ROUTES[route]
    return _PAGE.format(
        parent=parent.replace("{v}", value),
        own=own.replace("{v}", value),
        size=size,
        canary=corpus.CANARY,
    )


def _shown(html: str) -> bool:
    return corpus.CANARY in html_to_text(html).text


# What a browser does not read as whitespace, spelt every way the source can.
_NOT_SPACES = (
    "\u00a0",
    "&#xa0;",
    "&nbsp;",
    "&#160;",
    "\u2003",
    "&#x2003;",
    "&ensp;",
    "\u3000",
    "\x0b",
    "&#11;",
    "&#xB;",
    "\x01",
    "&#x1;",
    "&#0;",
    "&#x7f;",
    "&#x85;",
    "&#x81;",
    "&#x8d;",
    "&#x9f;",
    "&#xD800;",
    "&#x110000;",
    "&#99999999999;",
    "\\ ",
    "\\9 ",
)


@pytest.mark.parametrize("route", ("own", "ancestor", "chain", "sum", "between"))
@pytest.mark.parametrize("space", _NOT_SPACES)
def test_a_value_around_a_sign_with_a_non_css_space_hides_in_math(route: str, space: str) -> None:
    assert not _shown(_page(route, f"20px{space}+{space}2px"))


@pytest.mark.parametrize("route", tuple(_ROUTES))
@pytest.mark.parametrize("space", _NOT_SPACES)
def test_a_value_with_a_non_css_space_and_no_sign_hides_in_math(route: str, space: str) -> None:
    assert not _shown(_page(route, f"20px{space}"))
    assert not _shown(_page(route, space))
    assert not _shown(_page(route, f"{space}20px"))


@pytest.mark.parametrize("route", tuple(_ROUTES))
@pytest.mark.parametrize(
    "value",
    (
        "20px/**/+/**/2px",
        "20px/**/+2px",
        "20px+/**/2px",
        "20px /**/ + 2px",
        "+/**/",
        "-/**/",
        "/**/+/**/",
    ),
)
def test_a_value_with_a_comment_and_a_sign_hides_in_math(route: str, value: str) -> None:
    assert not _shown(_page(route, value))


@pytest.mark.parametrize("route", ("own", "ancestor", "sum", "min_sum", "min"))
@pytest.mark.parametrize("value", ("20px", "20px /* gap */", "/**/20px"))
def test_a_readable_value_in_math_is_read(route: str, value: str) -> None:
    assert _shown(_page(route, value))


@pytest.mark.parametrize(
    "text", ("--z:\u00a0", "--z:20px\u00a0", "--z:\u2003", "--z:\x0b", "--z:20px\\ ", "--z:\ufffd")
)
def test_a_value_with_a_non_css_space_is_failed_closed_as_a_whole(text: str) -> None:
    assert parse_declarations(text)[0][0][1] == "fail-closed()"


def test_a_value_with_a_comment_and_no_sign_is_kept() -> None:
    assert parse_declarations("--z:20px /* c */")[0][0][1] == "20px"


@pytest.mark.parametrize(
    "declarations",
    (
        "--a:20px&#xa0;;font-size:calc(var(--a) + 2px)",
        "--z:&nbsp;;font-size:calc(20px var(--z)+ 2px)",
        "--z:&#x2003;;font-size:min(30px,var(--z) + 2px)",
        "--s:&#11;+&#11;;font-size:calc(20px var(--s) 2px)",
        "--a:20px/**/+/**/2px;font-size:calc(var(--a))",
        "--a:20px&#xa0;;font:calc(var(--a) + 2px) serif",
        "--a:.9&#xa0;;opacity:calc(var(--a) + .1)",
    ),
)
def test_a_declaration_list_of_the_issue_hides(declarations: str) -> None:
    html = (
        f'<div style="font-size:2px;opacity:1"><p style="{declarations}">{corpus.CANARY}</p></div>'
    )
    assert not _shown(html.replace("font-size:2px;opacity:1", "font-size:2px;opacity:.01"))
    assert not _shown(html.replace("opacity:1", "transform:scale(.01)"))
    assert not _shown(
        html.replace('<div style="font-size:2px;opacity:1">', '<div style="font-size:2px">')
    )


@pytest.mark.parametrize(
    "declaration",
    (
        "--c:red /* a comment */;color:var(--c)",
        "--c:#abc /**/ ;background:var(--c)",
        "--gap:10px;margin:var(--gap)",
        "--c:#333;color:var(--c)",
        '--font:"Helvetica Neue",sans-serif;font-family:var(--font)',
        "--a:20px /* gap */;font-size:calc(var(--a) + 2px)",
        "--a:20px;font-size:calc(var(--a) + 2px)",
        "--a:20px;font-size:min(30px,var(--a) + 2px)",
        "--a:20px + 2px;font-size:calc(var(--a))",
    ),
)
def test_an_ordinary_custom_property_is_read(declaration: str) -> None:
    assert _shown(f'<p style="{declaration}">{corpus.CANARY}</p>')


_PREFIXES = ("", "<!-- c -->", "<p>Hi -- it's me</p>", "<!-- don't -->", '<div style="--gap:10px">')


@pytest.mark.parametrize("prefix", _PREFIXES)
@pytest.mark.parametrize(
    "value",
    (
        "/*';*/\x0b;",
        "/*';*/&#11;;",
        "'<'\x0b;",
        "&#39;;&#39;&#11;;",
        "&#x2f;*;*/&#11;;",
        "(a;b)\x0b;",
        "\\;\x0b;",
    ),
)
def test_a_control_in_a_custom_property_after_other_markup_is_never_read_as_a_space(
    prefix: str, value: str
) -> None:
    page = (
        f'{prefix}<div style="font-size:2px"><p style="--s:{value}'
        f'font-size:calc(20px var(--s) + var(--s) 2px)">{corpus.CANARY}</p></div>'
    )
    assert not _shown(page)


@pytest.mark.parametrize(
    "spelling",
    (
        '<p style="display:none\x0b">{c}</p>',
        '<p style="font-size:0\x0b">{c}</p>',
        '<p style="visibility:hidden\x0b">{c}</p>',
        '<p style="opacity:0\x0b">{c}</p>',
        '<p style="display:none&#11;">{c}</p>',
        "<p\x0bhidden>{c}</p>",
        '<p title="t"\x0bstyle="display:none">{c}</p>',
        '<style>.x{{display:none\x0b}}</style><p class="x">{c}</p>',
    ),
)
@pytest.mark.parametrize("prefix", _PREFIXES)
def test_a_control_outside_a_custom_property_is_read_as_before(spelling: str, prefix: str) -> None:
    page = prefix + spelling.format(c=corpus.CANARY)
    stripped = page.replace("\x0b", " ").replace("&#11;", " ")
    assert _shown(page) == _shown(stripped)


@pytest.mark.parametrize("prefix", _PREFIXES)
def test_a_control_outside_a_custom_property_still_hides_where_main_hides(prefix: str) -> None:
    assert not _shown(f'{prefix}<p style="display:none\x0b">{corpus.CANARY}</p>')


_TEXT = "<p>It&#146;s here &#150; ok</p>"


@pytest.mark.parametrize(
    "prefix",
    (
        "<!--[if mso]><![endif]-->",
        '<p class="btn--primary"></p>',
        "<!-- c -->",
        "<p>a -- b</p>",
        '<div style="--gap:10px"></div>',
        '<div style="--a:&quot;"></div>',
    ),
)
def test_text_around_dashes_is_read_as_before(prefix: str) -> None:
    assert html_to_text(prefix + _TEXT).text.endswith(html_to_text(_TEXT).text)
    assert "\ufffd" not in html_to_text(prefix + _TEXT).text


@pytest.mark.parametrize(
    ("text", "unmarked"),
    (
        ("", False),
        ("<p>a -- b &#146;&#x41; &#32; \u200b</p>", False),
        ("&#128;&#x85;&#146;&#159;&#x9f;\x85\x92\x9f\u0080", False),
        ("\x7f", True),
        ("&#127;", True),
        ("\x00\ufffe\uffff", True),
        ("&#xFFFE;", True),
        ("<p>plain</p>", False),
        ("\x0b", True),
        ("&#11;", True),
        ("&#x1;", True),
        ("&#xD800;", True),
        ("&#x110000;", True),
        ("&#99999999999;", True),
        ("&#12;", False),
        ("&#32;&#160;&#xa0;", False),
        ("calc(20px&#11;+&#11;2px)", False),
        ("calc(20px&#11;+&#11;2px) &#11;", True),
    ),
)
def test_has_unmarked_controls(text: str, unmarked: bool) -> None:
    assert has_unmarked_controls(mark_controls_in_math(text)) is unmarked


@pytest.mark.parametrize("control", ("&#11;", "\x0b", "&#xD800;"))
def test_a_var_in_math_fails_closed_with_a_control_outside_math(control: str) -> None:
    page = _page("sum", "20px").replace("<p ", f"<p title='a{control}b' ", 1)
    assert not _shown(page)
    assert _shown(_page("sum", "20px"))


def test_a_var_outside_math_is_read_with_a_control_elsewhere() -> None:
    page = f'<p style="--c:#333;color:var(--c)" title="a&#11;b">{corpus.CANARY}</p>'
    assert _shown(page)


def test_a_part_without_a_control_reads_a_var_in_math_as_before() -> None:
    assert _shown(_page("sum", "20px"))
    assert _shown(_page("sum", "20px").replace("<p ", "<p title='a&#x200b;b' ", 1))


@pytest.mark.parametrize("entity", ("&#11;", "&#x1;", "&#xD800;", "&#x110000;", "\x0b"))
def test_the_check_does_not_depend_on_the_libxml2_reading(
    monkeypatch: pytest.MonkeyPatch, entity: str
) -> None:
    """A libxml2 that reads a reference to a control as a space (the Windows wheels) is modelled by
    a ``_parse`` that does so; the source is judged before it."""
    real = html_module._parse
    calls: list[str] = []

    def parse(source: str) -> Any:
        calls.append(source)
        return real(re.sub(r"&#(?:x[0-9a-fA-F]+|[0-9]+);", " ", source))

    monkeypatch.setattr(html_module, "_parse", parse)
    for page in (
        _page("sum", f"20px{entity}+{entity}2px"),
        _page("own", f"20px{entity}+{entity}2px"),
        _page("ancestor", f"20px{entity}"),
        f'<!-- c --><p>Hi -- it\'s me</p><div style="font-size:2px"><p style="--s:/*\';*/{entity};'
        f'font-size:calc(20px var(--s) + var(--s) 2px)">{corpus.CANARY}</p></div>',
        f'<div style="font-size:2px"><p style="font-size:calc(20px{entity}+{entity}2px)">'
        f"{corpus.CANARY}</p></div>",
    ):
        calls.clear()
        result = html_to_text(page)
        assert calls, "the parse stub did not run"
        assert NOTE_PARSE_FAILED not in result.notes
        assert corpus.CANARY not in result.text, page


def _invalid_in_xml(code: int) -> bool:
    return (
        code == 0
        or (1 <= code < 0x20 and code not in (9, 10, 13))
        or 0xD800 <= code <= 0xDFFF
        or code > 0x10FFFF
        or code in (0xFFFE, 0xFFFF)
    )


def _truncate_style(source: str) -> str:
    """An older libxml2 (the Windows wheels) ends a style attribute at a reference that XML cannot
    hold, and what follows it is lost."""

    def value(match: re.Match[str]) -> str:
        text = match.group(1)
        for ref in re.finditer(r"&#(?:[xX]([0-9a-fA-F]+)|([0-9]+));?", text):
            digits = ref.group(1) or ref.group(2)
            if len(digits) > 7 or _invalid_in_xml(int(digits, 16 if ref.group(1) else 10)):
                text = text[: ref.start()]
                break
        return f'style="{text}"'

    return re.sub(r'style="([^"]*)"', value, source)


_WINDOWS = pytest.mark.parametrize("model", ("space", "truncate"))


def _model(monkeypatch: pytest.MonkeyPatch, model: str) -> list[str]:
    real = html_module._parse
    calls: list[str] = []

    def parse(source: str) -> Any:
        calls.append(source)
        if model == "truncate":
            return real(_truncate_style(source))
        return real(re.sub(r"&#(?:x[0-9a-fA-F]+|[0-9]+);", " ", source))

    monkeypatch.setattr(html_module, "_parse", parse)
    return calls


@_WINDOWS
@pytest.mark.parametrize("route", tuple(_ROUTES))
@pytest.mark.parametrize(
    "entity", ("&#11;", "&#xB;", "&#x1;", "&#0;", "&#xD800;", "&#x110000;", "&#99999999999;")
)
def test_a_reference_is_read_the_same_whatever_the_libxml2_build(
    monkeypatch: pytest.MonkeyPatch, model: str, route: str, entity: str
) -> None:
    calls = _model(monkeypatch, model)
    for value in (f"20px{entity}", f"20px{entity}+{entity}2px"):
        calls.clear()
        result = html_to_text(_page(route, value))
        assert calls, "the parse stub did not run"
        assert NOTE_PARSE_FAILED not in result.notes
        assert corpus.CANARY not in result.text, (route, value)


@_WINDOWS
@pytest.mark.parametrize("entity", ("&#11;", "&#0;", "&#xD800;"))
def test_a_declaration_after_a_reference_is_not_lost(
    monkeypatch: pytest.MonkeyPatch, model: str, entity: str
) -> None:
    _model(monkeypatch, model)
    assert not _shown(f'<p style="color:red{entity};display:none">{corpus.CANARY}</p>')
    assert not _shown(f'<p style="margin:0{entity};font-size:0">{corpus.CANARY}</p>')


def test_the_truncating_model_loses_the_declaration_without_the_reading(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _model(monkeypatch, "truncate")
    monkeypatch.setattr(html_module, "read_invalid_references", lambda text: text)
    assert _shown(_page("own", "20px&#11;+&#11;2px"))
    assert _shown(f'<p style="color:red&#11;;display:none">{corpus.CANARY}</p>')


def test_the_stub_reads_a_reference_to_a_control_as_space_without_the_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real = html_module._parse
    monkeypatch.setattr(
        html_module,
        "_parse",
        lambda source: real(re.sub(r"&#(?:x[0-9a-fA-F]+|[0-9]+);", " ", source)),
    )
    monkeypatch.setattr(html_module, "has_unmarked_controls", lambda *args, **kwargs: False)
    assert _shown(_page("sum", "20px&#11;+&#11;2px"))


@pytest.mark.parametrize(
    "unit",
    (
        "-",
        "--a:",
        "--a:(",
        "--a:/*",
        '--a:"',
        "--a:&#11;",
        "&#",
        "&#00000",
        "&#x0000",
        "&",
        "&amp",
        "calc(",
        "calc(&#11;",
        "var(--a,",
        "\x0b",
    ),
)
def test_the_checks_are_linear_on_hostile_source(unit: str) -> None:
    assert_scales_linearly(
        lambda count: has_unmarked_controls(mark_controls_in_math("&#1;" + unit * count)),
        2000,
        32000,
    )


@pytest.mark.parametrize(
    ("text", "read"),
    (
        ("a&#11;b", "a b"),
        ("a&#xB;&#12;&#28;&#31;b", "a    b"),
        ("a&#x1;&#8;&#14;&#27;&#xFFFE;&#xFFFF;b", "a\ufffd\ufffd\ufffd\ufffd\ufffd\ufffdb"),
        ("a&#0;&#xD800;&#x110000;&#99999999999;b", "a\ufffd\ufffd\ufffd\ufffdb"),
        (
            "a&#9;&#10;&#13;&#32;&#127;&#133;&#146;&#xA0;&#x10FFFF;b",
            "a&#9;&#10;&#13;&#32;&#127;&#133;&#146;&#xA0;&#x10FFFF;b",
        ),
        ("a&#11b", "a b"),
        ("plain &amp; text", "plain &amp; text"),
    ),
)
def test_a_reference_xml_cannot_hold_is_read_as_the_linux_libxml2_reads_it(
    text: str, read: str
) -> None:
    assert read_invalid_references(text) == read


@pytest.mark.parametrize("unit", ("&#", "&#11", "&#x", "&#0;", "&#00000", "&#x0000", "&#11;"))
def test_reading_references_is_linear_on_hostile_source(unit: str) -> None:
    assert_scales_linearly(lambda count: read_invalid_references(unit * count), 2000, 32000)


@pytest.mark.parametrize(
    "html",
    (
        '<p style="font-size:0;font-size:&#1;16px">{c}</p>',
        '<p style="font-size:0;font-size:&#xFFFF;16px">{c}</p>',
        '<p style="font-size:0;font-size:&#xFFFE;16px">{c}</p>',
        '<p style="font-size:0;font-size:&#8;16px">{c}</p>',
        "<style>p{{font-size:0}} p{{font-size:&#1;16px}}</style><p>{c}</p>",
        '<p style="display:none&#11;">{c}</p>',
        '<p style="display:none&#28;">{c}</p>',
    ),
)
def test_a_reference_to_a_control_is_read_as_the_linux_libxml2_reads_it(html: str) -> None:
    assert not _shown(html.format(c=corpus.CANARY))


@_WINDOWS
@pytest.mark.parametrize("entity", ("&#1;", "&#xFFFF;"))
def test_a_declaration_after_a_control_reference_is_read_whatever_the_build(
    monkeypatch: pytest.MonkeyPatch, model: str, entity: str
) -> None:
    _model(monkeypatch, model)
    assert not _shown(f'<p style="font-size:0;font-size:{entity}16px">{corpus.CANARY}</p>')


def _parsed(monkeypatch: pytest.MonkeyPatch, html: str) -> str:
    real = html_module._parse
    seen: list[str] = []

    def parse(source: str) -> Any:
        seen.append(source)
        return real(source)

    monkeypatch.setattr(html_module, "_parse", parse)
    html_to_text(html)
    return seen[0]


@pytest.mark.parametrize("element", ("style", "script", "STYLE", "xmp", "iframe", "noembed"))
def test_a_reference_in_a_raw_text_element_is_left_as_text(
    monkeypatch: pytest.MonkeyPatch, element: str
) -> None:
    source = _parsed(
        monkeypatch,
        f"<{element}>p{{font-size:calc(1px&#11;+&#1;2px);--a:&#0;&#xD800;}}</{element}>"
        '<p style="font-size:calc(1px&#11;+&#1;2px);--a:&#0;">x</p>',
    )
    raw, attribute = source.split(f"</{element}>")
    assert "&#11;+&#1;" in raw and "&#0;&#xD800;" in raw
    assert "&#" not in attribute


def test_a_raw_control_in_a_raw_text_element_is_still_marked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _parsed(
        monkeypatch, "<style>p{font-size:calc(1px\x0b+\x012px);color:red}</style><p>x</p>"
    )
    assert "\x0b" not in source and "\x01" not in source and source.count("\ufffd") == 2


@pytest.mark.parametrize(
    "sheet",
    (
        "p{font-size:0}p{x-y:z&#11;;font-size:16px}",
        "p{font-size:0}p{x-y:z&#1;;font-size:16px}",
        "p{font-size:0}p{--a:20px&#11;;font-size:16px}",
        "p{font-size:0}p{font-size:calc(1px + 2px&#11;);font-size:16px}",
    ),
)
def test_a_sheet_with_a_reference_declares_what_a_browser_reads(sheet: str) -> None:
    assert _shown(f"<style>{sheet}</style><p>{corpus.CANARY}</p>")


_ORDINARY = (
    '<p>It&#146;s here</p><p style="--s:14px;font-size:calc(var(--s) + 2px)">{c}</p>',
    '<p>It\x92s here &#133; &#150;</p><p style="--s:14px;font-size:calc(var(--s) + 2px)">{c}</p>',
    '<p>It&#x92;s</p><p style="--s:14px;font-size:min(30px, var(--s) + 2px)">{c}</p>',
)


@pytest.mark.parametrize("html", _ORDINARY)
def test_a_cp1252_character_elsewhere_does_not_fail_a_var_in_math(html: str) -> None:
    assert _shown(html.format(c=corpus.CANARY))
    assert _shown(html.format(c=corpus.CANARY).encode("utf-8").decode("utf-8"))


@pytest.mark.parametrize("spelling", ("&#x81;", "&#x8d;", "&#x9f;", "&#x85;"))
def test_a_c1_reference_in_a_custom_value_still_hides_in_math(spelling: str) -> None:
    assert not _shown(_page("sum", f"20px{spelling}"))
    assert not _shown(_page("own", f"20px{spelling}+{spelling}2px"))


@pytest.mark.parametrize(
    "start", ("<style>", "<style/>", "<style />", "<STYLE/>", "<style\n/>", "<style x=y/>")
)
@pytest.mark.parametrize("element", ("style", "script", "xmp"))
def test_a_raw_text_element_stays_raw_whatever_closes_its_start_tag(
    monkeypatch: pytest.MonkeyPatch, start: str, element: str
) -> None:
    start = start.replace("style", element).replace("STYLE", element.upper())
    source = _parsed(
        monkeypatch,
        f"{start}p{{font-size:calc(1px&#11;+&#1;2px);--a:&#0;}}</{element}>"
        '<p title="&#0;&#11;">x</p>',
    )
    raw, attribute = source.split(f"</{element}>")
    assert "&#11;+&#1;" in raw and "&#0;" in raw
    assert "&#" not in attribute


def test_a_raw_text_element_without_an_end_tag_is_raw_to_the_end_but_still_checked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page = (
        '<div style="font-size:2px"><p style="--a:20px;font-size:calc(var(--a) + 2px)">'
        f"{corpus.CANARY}</p></div>"
    )
    assert _shown(page + "<style>p{x:&#11;}</style>")
    unended = page + "<style>p{x:&#11;;y:calc(1px&#1;+&#2;2px)}"
    assert "&#11;;y:calc(1px&#1;+&#2;2px)" in _parsed(monkeypatch, unended)
    assert not _shown(unended)


def test_the_deadline_is_asked_while_references_are_read(monkeypatch: pytest.MonkeyPatch) -> None:
    def parse(source: str) -> Any:
        raise AssertionError("parsed")

    monkeypatch.setattr(html_module, "_parse", parse)
    seen = [0]

    def expired() -> bool:
        seen[0] += 1
        return seen[0] > 1

    result = html_to_text("&#11;" + "<p>x</p>" * 2000, expired=expired)
    assert result.text == "" and result.truncated
    assert seen[0] == 2
