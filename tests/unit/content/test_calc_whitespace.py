"""Binary + and - in math need whitespace on both sides; a browser rejects the rest (T-04, #366)."""

from __future__ import annotations

import re

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from mailferret.content.css import Flag, evaluate, mark_controls_in_values, parse_declarations
from mailferret.content.html import html_to_text
from tests.fixtures import corpus
from tests.unit.content.timing import assert_scales_linearly


def _tiny(value: str) -> Flag | None:
    return evaluate(parse_declarations(f"font-size:{value}")[0]).tiny


def _shown(html: str) -> bool:
    return corpus.CANARY in html_to_text(html).text


def _size_shown(value: str, parent: str = "") -> bool:
    html = f'<p style="font-size:{value}">{corpus.CANARY}</p>'
    return _shown(f'<div style="{parent}">{html}</div>' if parent else html)


# What a browser drops, so the size stays what an earlier declaration or the parent left.
REJECTED = (
    "calc(20px+ 2px)",
    "calc(20px- 2px)",
    "calc(20px +2px)",
    "calc(20px -2px)",
    "calc(20px+2px)",
    "calc(20px-2px)",
    "calc(20px+\t2px)",
    "calc(20px\n+2px)",
    "calc((20px)+(2px))",
    "calc((20px) +(2px))",
    "calc((20px)+ (2px))",
    "calc(20px+(2px))",
    "calc(20px -(2px))",
    "calc(20px +calc(2px))",
    "calc(20px + (2px+ 3px))",
    "calc(20px + (2px +3px))",
    "calc((20px+ 2px) + 3px)",
    "calc(calc(20px+ 2px) + 3px)",
    "calc(20px + calc(2px-3px))",
    "calc(2px*3 +20px)",
    "calc(2px*3+ 20px)",
    "calc(20px/**/+2px)",
    "calc(20px+/**/2px)",
    "calc(20px/**/+/**/2px)",
    "calc(20px /**/ + 2px)",
    "calc(20px\u00a0+\u00a02px)",
    "calc(20px\u2003+\u20032px)",
    "calc(20px\x0b+\x0b2px)",
    "calc(20px\x01+\x012px)",
    "calc(20px\x85+\x852px)",
    "calc(20px\\ + 2px)",
    "calc(20px \\+ 2px)",
    "calc(20px\\20 +\\20 2px)",
    "calc(20px\\9 +\\9 2px)",
    "calc(1px + calc(20px/**/+/**/2px))",
    "calc((20px/**/)+ (2px))",
    "min(30px,20px/**/+/**/2px)",
    "max(10px,20px\u00a0+\u00a02px)",
    "clamp(16px,20px\x0b+\x0b2px,24px)",
    "clamp(16px,calc(20px/**/+/**/2px),24px)",
    "CALC(20px/**/+/**/2px)",
    "-moz-calc(20px/**/+/**/2px)",
    "-webkit-calc(20px\u00a0+\u00a02px)",
    "clamp(16px,1vw+ 8px,24px)",
    "clamp(16px,calc(1vw+ 8px),24px)",
    "min(20px+ 2px,30px)",
    "min(30px,20px +2px)",
    "max(20px+ 2px,30px)",
    "max(10px,20px+2px)",
    "clamp(16px,20px+ 2px,24px)",
    "clamp(16px,20px -2px,24px)",
    "clamp(16px+ 2px,20px,24px)",
    "clamp(16px,20px,24px- 2px)",
    "clamp(16px,calc(20px+ 2px),24px)",
    "calc(1em+ 2px)",
    "calc(1em +2px)",
    "calc(100%+ 2px)",
    "calc(100%-2px)",
    "calc(1vw+ 20px)",
    "calc(1rem+ 2px)",
    "-webkit-calc(20px+ 2px)",
)

# Whitespace or a sign on a number, as a browser reads them.
ACCEPTED = (
    "calc(20px + 2px)",
    "calc(20px - 2px)",
    "calc(20px  +  2px)",
    "calc(20px + 2px) /* a comment outside the math */",
    "/**/calc(20px + 2px)",
    "calc(20px + 2px)/**/",
    "calc(20px\n+\t2px)",
    "calc(20px\r\n-\f2px)",
    "calc( 20px + 2px )",
    "calc((20px) + (2px))",
    "calc(20px + (2px + 3px))",
    "calc(20px + calc(2px - 3px))",
    "calc(-2px + 20px)",
    "calc(+2px + 20px)",
    "calc(20px - -2px)",
    "calc(20px + -2px)",
    "calc(20px + +2px)",
    "calc(-2px*-10)",
    "calc(2px*+10)",
    "calc(2px * +10)",
    "calc(2px*3 + 20px)",
    "min(20px + 2px,30px)",
    "max(20px - 2px, 10px)",
    "clamp(16px,20px + 2px,24px)",
    "clamp(16px, calc(20px - 2px), 24px)",
)


@pytest.mark.parametrize("value", REJECTED)
def test_math_without_whitespace_around_a_binary_sign_hides(value: str) -> None:
    assert _tiny(value) is Flag.ON
    assert not _size_shown(value)


@pytest.mark.parametrize("value", REJECTED)
def test_a_rejected_size_does_not_clear_an_earlier_tiny_one(value: str) -> None:
    html = f'<p style="font-size:2px;font-size:{value};transform:scale(.6)">{corpus.CANARY}</p>'
    assert not _shown(html)


@pytest.mark.parametrize("value", REJECTED)
def test_a_rejected_size_under_a_shrunk_parent_hides(value: str) -> None:
    assert not _size_shown(value, "font-size:.3em")
    chain = '<div style="font-size:.3em">' * 3
    html = f'{chain}<p style="font-size:{value}">{corpus.CANARY}</p>{"</div>" * 3}'
    assert not _shown(html)


@pytest.mark.parametrize("value", REJECTED)
def test_a_rejected_size_in_the_font_shorthand_hides(value: str) -> None:
    html = f'<p style="font-size:2px;font:{value} serif;transform:scale(.6)">{corpus.CANARY}</p>'
    assert not _shown(html)


@pytest.mark.parametrize("value", REJECTED)
def test_a_rejected_size_in_a_style_sheet_or_a_custom_property_hides(value: str) -> None:
    sheet = f"<style>p{{font-size:2px;font-size:{value};transform:scale(.6)}}</style>"
    assert not _shown(f"{sheet}<p>{corpus.CANARY}</p>")
    custom = f"--s:{value};font-size:2px;font-size:var(--s);transform:scale(.6)"
    assert not _shown(f'<p style="{custom}">{corpus.CANARY}</p>')


@pytest.mark.parametrize(
    "entity", ("&#xb;", "&#11;", "&#1;", "&#x85;", "&nbsp;", "&#xA0;", "&#160;", "&ensp;")
)
def test_a_character_reference_for_a_non_css_space_in_math_hides(entity: str) -> None:
    value = f"calc(20px{entity}+{entity}2px)"
    assert not _shown(
        f'<p style="font-size:2px;font-size:{value};transform:scale(.6)">C</p>'.replace(
            "C", corpus.CANARY
        )
    )


@pytest.mark.parametrize(
    ("text", "marked"),
    (
        ("calc(1px&#11;+&#x1;2px)", "calc(1px\ufffd+\ufffd2px)"),
        ("calc(1px&#0000011;+&#X0B;2px)", "calc(1px\ufffd+\ufffd2px)"),
        ("calc(1px&#11+&#1;2px)", "calc(1px\ufffd+\ufffd2px)"),
        ("calc(1px\x0b+\x012px)", "calc(1px\ufffd+\ufffd2px)"),
        ("calc(1px&#12;+&#32;2px)", "calc(1px&#12;+&#32;2px)"),
        ("calc(1px&#99999999999;+&#xFFFFFFFF;2px)", "calc(1px\ufffd+\ufffd2px)"),
        ("&#11; calc(1px + 2px) &#1;", "&#11; calc(1px + 2px) &#1;"),
    ),
)
def test_a_control_character_or_reference_to_one_in_math_is_marked(text: str, marked: str) -> None:
    assert mark_controls_in_values(text) == marked


_PAST_CODE_SPACE = (
    "&#x110000;",
    "&#xFFFFFF;",
    "&#1114112;",
    "&#9999999;",
    "&#99999999999;",
    "&#xFFFFFFFF;",
    "&#xD800;",
    "&#55296;",
    "&#0;",
    f"&#{'9' * 5000};",
    f"&#x{'F' * 5000};",
)


@pytest.mark.parametrize("entity", _PAST_CODE_SPACE)
def test_a_reference_past_the_code_space_in_math_is_marked(entity: str) -> None:
    value = f"calc(20px{entity}+{entity}2px)"
    assert mark_controls_in_values(value) == "calc(20px\ufffd+\ufffd2px)"
    attribute = (
        f'<p style="font-size:2px;font-size:{value};transform:scale(.6)">{corpus.CANARY}</p>'
    )
    sheet = f"<style>p{{font-size:2px;font-size:{value};transform:scale(.6)}}</style>"
    assert not _shown(attribute)
    assert not _shown(f"{sheet}<p>{corpus.CANARY}</p>")


_AROUND = "20px/**/+/**/2px"
_PAGE = '<div style="font-size:2px;{parent}"><p style="{own}font-size:{size}">C</p></div>'
_SUBSTITUTED = {
    "own": ("", "--a:{v};", "calc(var(--a))"),
    "ancestor": ("--a:{v}", "", "calc(var(--a))"),
    "chain": ("--a:{v};--b:var(--a)", "", "calc(var(--b))"),
    "fallback": ("--a:{v}", "", "calc(var(--m,var(--a)))"),
    "min": ("--a:{v}", "", "min(30px,var(--a))"),
    "clamp": ("--a:{v}", "", "clamp(16px,var(--a),24px)"),
}


def _substituted(route: str, value: str) -> str:
    parent, own, size = _SUBSTITUTED[route]
    page = _PAGE.format(parent=parent, own=own, size=size).replace("{v}", value)
    return page.replace("C</p>", corpus.CANARY + "</p>")


@pytest.mark.parametrize("route", _SUBSTITUTED)
@pytest.mark.parametrize(
    "value",
    (_AROUND, "20px&#xa0;+&#xa0;2px", "20px&#11;+&#11;2px", "20px\\ + 2px", "20px -/**/2px"),
)
def test_a_custom_property_with_a_sign_and_a_hidden_space_hides_in_math(
    route: str, value: str
) -> None:
    assert not _shown(_substituted(route, value))


_HIDDEN_SPACES = (
    "&#11;",
    "&#x1;",
    "&#1;",
    "&#0;",
    "&#x7f;",
    "&#xD800;",
    "&#x110000;",
    "&#99999999999;",
    "\x0b",
    "\x01",
)


@pytest.mark.parametrize("route", _SUBSTITUTED)
@pytest.mark.parametrize("spelling", _HIDDEN_SPACES)
def test_a_control_in_a_custom_property_value_is_marked_before_the_parse(
    route: str, spelling: str
) -> None:
    page = _substituted(route, f"20px{spelling}+{spelling}2px")
    marked = mark_controls_in_values(page)
    assert "&#" not in marked
    assert not any(c in marked for c in "\x0b\x01\x7f")
    assert marked.count("\ufffd") == 2
    assert not _shown(page)


def test_a_control_reference_in_a_style_sheet_custom_property_is_marked() -> None:
    sheet = "<style>p{--a:20px&#11;+&#11;2px;font-size:calc(var(--a))}</style>"
    assert mark_controls_in_values(sheet).count("\ufffd") == 2
    assert not _shown(
        f"<style>div{{font-size:2px}}</style><div>{sheet}<p>{corpus.CANARY}</p></div>"
    )


@pytest.mark.parametrize("route", ("own", "ancestor", "min"))
def test_a_custom_property_spaced_with_whitespace_is_read_in_math(route: str) -> None:
    assert _shown(_substituted(route, "20px + 2px"))


@pytest.mark.parametrize(
    "declaration",
    (
        "--c:red /* a comment */;color:var(--c)",
        "--c:red&#xa0;;color:var(--c)",
        "--c:#abc /**/ ;background:var(--c)",
        "--a:20px /* gap */;font-size:calc(var(--a) + 2px)",
        "--a:20px;font-size:calc(var(--a) + 2px)",
    ),
)
def test_a_custom_property_without_a_sign_is_unaffected(declaration: str) -> None:
    assert _shown(f'<p style="{declaration}">{corpus.CANARY}</p>')


def test_a_form_feed_between_operands_is_whitespace() -> None:
    html = f'<p style="font-size:calc(20px&#12;+&#12;2px)">{corpus.CANARY}</p>'
    assert _shown(html)


@pytest.mark.parametrize(
    "text",
    (
        "margin:1px/**/+/**/2px",
        "margin:1px/**/-/**/2px;padding:calc(1px + 2px)",
        "width:1px/* c */+ 2px;height:2px",
        "background:url(a.png)/**/+/**/red",
        "font-family:a/**/+/**/b",
        "color:red/**/;font-size:calc(20px + 2px)",
    ),
)
def test_a_comment_beside_a_sign_outside_math_parses_as_a_space(text: str) -> None:
    from mailferret.content.css import strip_comments

    assert parse_declarations(text) == parse_declarations(strip_comments(text)[0])


def test_a_comment_beside_a_sign_in_a_selector_reads_as_a_space() -> None:
    from mailferret.content.css import parse_stylesheet, strip_comments

    css = "p/**/+/**/p{font-size:20px}.a/**/+/**/.b{color:red}p{font-size:calc(20px + 2px)}"
    plain = strip_comments(css)[0]
    assert parse_stylesheet(css).style_for("p", (), None) == parse_stylesheet(plain).style_for(
        "p", (), None
    )


@pytest.mark.parametrize("value", ACCEPTED)
def test_math_with_whitespace_and_signed_numbers_is_read_as_before(value: str) -> None:
    assert _tiny(value) is Flag.INHERIT
    assert _size_shown(value)


@pytest.mark.parametrize(
    ("spaced", "glued"),
    (
        ("calc(20px + 2px)", "calc(20px+ 2px)"),
        ("calc(1px - 0.1px)", "calc(1px-0.1px)"),
        ("clamp(1px, calc(0.5px + 0.5px), 1px)", "clamp(1px, calc(0.5px+0.5px), 1px)"),
    ),
)
def test_the_value_is_the_same_apart_from_the_whitespace(spaced: str, glued: str) -> None:
    assert _tiny(glued) is Flag.ON
    assert _tiny(spaced) is (Flag.ON if "1px" in spaced else Flag.INHERIT)


@pytest.mark.parametrize("value", ("calc(.9+ .1)", "calc(.9 +.1)", "calc(.9+.1)", "min(1+ 0,1)"))
@pytest.mark.parametrize("property_name", ("opacity", "fill-opacity"))
def test_a_rejected_opacity_hides(value: str, property_name: str) -> None:
    assert not _shown(f'<p style="{property_name}:{value}">{corpus.CANARY}</p>')


def test_an_accepted_opacity_sum_is_read() -> None:
    assert _shown(f'<p style="opacity:calc(.9 + .1)">{corpus.CANARY}</p>')


_TERM = st.integers(1, 3).map(lambda n: f"{n}px")
_PAIR = st.tuples(_TERM, st.sampled_from("+-"), _TERM).map(lambda t: f"({t[0]} {t[1]} {t[2]})")
_OPERAND = st.one_of(_TERM, _PAIR)


@st.composite
def _spaced_sum(draw: st.DrawFn) -> str:
    text = f"{draw(st.integers(30, 40))}px"
    for sign, operand in draw(st.lists(st.tuples(st.sampled_from("+-"), _OPERAND), max_size=4)):
        text = f"({text}) {sign} {operand}" if draw(st.booleans()) else f"{text} {sign} {operand}"
    return f"calc({text} + 1px)"


@settings(deadline=None)
@given(_spaced_sum(), st.data(), st.sampled_from(("{} ", " {}", "{}")))
def test_glueing_any_binary_sign_hides_where_the_spaced_form_does_not(
    spaced: str, data: st.DataObject, glue: str
) -> None:
    assert _tiny(spaced) is Flag.INHERIT
    signs = [m for m in re.finditer(r" ([+-]) ", spaced)]
    chosen = data.draw(st.sampled_from(signs))
    glued = spaced[: chosen.start()] + glue.format(chosen.group(1)) + spaced[chosen.end() :]
    assert _tiny(glued) is Flag.ON
    assert not _size_shown(glued)


@pytest.mark.parametrize(
    "unit",
    ("-", "--a", "--a:", "--a:(", "calc(", "calc(&#11;", "--a:&#11;", "&#", "--a ", "var(--a,"),
)
def test_marking_values_is_linear_on_hostile_source(unit: str) -> None:
    assert_scales_linearly(
        lambda count: mark_controls_in_values("&#1;" + unit * count), 2000, 32000
    )
