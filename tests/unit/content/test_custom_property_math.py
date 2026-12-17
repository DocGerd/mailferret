"""A custom property substituted into math is checked as the math is (T-04, #369)."""

from __future__ import annotations

import re
from typing import Any

import pytest

from mailferret.content import html as html_module
from mailferret.content.css import mark_controls_in_values, parse_declarations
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
    "\x85",
    "&#x85;",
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


_SPANS = (
    ("--s:&#39;;&#39;&#11;+&#11;", 2),
    ("--s:&#x27;;&#x27;&#11;+&#11;", 2),
    ("--s:&quot;;&quot;&#11;+&#11;", 2),
    ("--s:&quot;;&#11;+&#11;", 2),
    ("--s:&#x2f;*;*/&#11;+&#11;", 2),
    ("--s:/&#42;;*/&#11;+&#11;", 2),
    ("--s:&bsol;;&#11;+&#11;", 2),
    ("--s:\\&#59;&#11;+&#11;", 2),
    ("--s:&#40;;&#11;+&#11;", 2),
    ("--s:&#x7b;;&#11;+&#11;", 2),
    ("--s:'<'&#11;+&#11;", 2),
    ("&#45;-s&#58;&#11;+&#11;", 2),
    ("-&#x2D;s:&#11;+&#11;", 2),
    ("&#0045;&#0045;s:&#11;+&#11;", 2),
    ("--s:/*;*/&#11;+&#11;", 2),
    ("--s:/*}*/&#11;+&#11;", 2),
    ("--s:/*<*/&#11;+&#11;", 2),
    ("--s:/* ; &#11;+&#11;", 2),
    ('--s:"a;b"&#11;+&#11;', 2),
    ('--s:"a\\";b"&#11;+&#11;', 2),
    ("--s:'a\\';b'&#11;+&#11;", 2),
    ("--s:url(a;b)&#11;+&#11;", 2),
    ("--s:url(a/*b;c)&#11;+&#11;", 2),
    ("--s:(a;b)&#11;+&#11;", 2),
    ("--s:[a;b]&#11;+&#11;", 2),
    ("--s:{a;b}&#11;+&#11;", 2),
    ("--s:((a;b);c)&#11;+&#11;", 2),
    ("--s:\\;&#11;+&#11;", 2),
    ("--s:&amp;&#11;+&#11;", 2),
    ("--s:a&amp;b&#11;+&#11;", 2),
    ("--s:a&semi;&#11;+&#11;", 2),
    ("--s:a}&#11;+&#11;", 2),
    ("--s:a]&#11;+&#11;", 2),
    ("--s:a)&#11;+&#11;", 2),
    ("--s:(a]&#11;+&#11;", 2),
    ("--s:\x0b+\x0b", 2),
)


@pytest.mark.parametrize(("source", "count"), _SPANS)
def test_a_custom_property_value_is_marked_to_its_end(source: str, count: int) -> None:
    for page in (
        f'<p style="{source}">x</p>',
        f"<style>p{{{source}}}</style>",
        f"<p style='{source}'>x</p>",
    ):
        marked = mark_controls_in_values(page)
        assert marked.count(_FFFD) >= count, marked
        assert "&#11;" not in marked and "\x0b" not in marked and "\x01" not in marked


@pytest.mark.parametrize(
    "source",
    (
        "--s:1px;&#11;",
        "--s:a&amp;b;&#11;",
        "--s:/* c */;&#11;",
        '--s:"a;b";&#11;',
        "--s:(a;b);&#11;",
        "--s:url(a;b);&#11;",
        "--s:(a)]};&#11;",
        "--s:\\\\;&#11;",
    ),
)
def test_the_marking_stops_where_the_value_does(source: str) -> None:
    assert mark_controls_in_values(f'<p style="{source}">x</p>') == f'<p style="{source}">x</p>'


@pytest.mark.parametrize("tail", ("&#11;", "&#146; &#150;", "x\x0b y", "&#xD800;"))
def test_text_after_a_value_is_left_alone(tail: str) -> None:
    text = f"--a:1px;{tail}"
    assert mark_controls_in_values(text) == text


@pytest.mark.parametrize("entity", ("&#11;", "&#x1;", "&#xD800;", "&#x110000;", "\x0b"))
def test_marking_does_not_depend_on_the_libxml2_reading(
    monkeypatch: pytest.MonkeyPatch, entity: str
) -> None:
    """A libxml2 that reads a reference to a control as a space (the Windows wheels) is modelled by
    a ``_parse`` that does so; the marking before it leaves nothing to read."""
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
        f'<div style="font-size:2px"><p style="font-size:calc(20px{entity}+{entity}2px)">'
        f"{corpus.CANARY}</p></div>",
    ):
        calls.clear()
        result = html_to_text(page)
        assert calls, "the parse stub did not run"
        assert NOTE_PARSE_FAILED not in result.notes
        assert corpus.CANARY not in result.text, page


def test_the_stub_reads_a_reference_to_a_control_as_space_without_the_marking(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real = html_module._parse
    monkeypatch.setattr(
        html_module,
        "_parse",
        lambda source: real(re.sub(r"&#(?:x[0-9a-fA-F]+|[0-9]+);", " ", source)),
    )
    monkeypatch.setattr(html_module, "mark_controls_in_values", lambda text: text)
    assert _shown(_page("sum", "20px&#11;+&#11;2px"))


@pytest.mark.parametrize(
    "unit",
    (
        "-",
        "--",
        "--a",
        "--a:",
        "--a:(",
        "--a:[{(",
        "--a:/*",
        "--a:/",
        '--a:"',
        "--a:'",
        "--a:url(",
        "--a:url(a;",
        "--a:&#11;",
        "--a:&#x27;",
        "--a:\\&",
        "--a:\\",
        "--a;",
        "--a:();",
        "--a:(;",
        "--&#45;",
        "&#45;",
        "&#",
        "&#00000",
        "&#x0000",
        "&",
        "&amp",
        "--a/",
        "calc(",
        "calc(&#11;",
        "var(--a,",
    ),
)
def test_marking_values_is_linear_on_hostile_source(unit: str) -> None:
    assert_scales_linearly(
        lambda count: mark_controls_in_values("&#1;" + unit * count), 2000, 32000
    )
