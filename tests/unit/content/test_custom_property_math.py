"""A custom property substituted into math is checked as the math is (T-04, #369)."""

from __future__ import annotations

import re
from typing import Any

import pytest

from mailferret.content import hoisting
from mailferret.content import html as html_module
from mailferret.content.css import (
    has_unmarked_controls,
    mark_controls_in_math,
    parse_declarations,
)
from mailferret.content.html import NOTE_PARSE_FAILED, html_to_text
from tests.fixtures import corpus
from tests.unit.content.timing import assert_scales_linearly

_FFFD = "\ufffd"
_PAGE = '<div style="font-size:2px;{parent}"><p style="{own}font-size:{size}">{canary}</p></div>'
_ROUTES = {
    "own": ("", "", "calc(var(--a));--a:{v}"),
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
        size=size.replace("{v}", value),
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
        "font-size:calc(20px var(--s) 2px);--s:&#11;+&#11;",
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
        f'{prefix}<div style="font-size:2px"><p style="'
        f'font-size:calc(20px var(--s) + var(--s) 2px);--s:{value}">{corpus.CANARY}</p></div>'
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
        f'<!-- c --><p>Hi -- it\'s me</p><div style="font-size:2px"><p style="'
        f"font-size:calc(20px var(--s) + var(--s) 2px);--s:/*';*/{entity};"
        f'">{corpus.CANARY}</p></div>',
        f'<div style="font-size:2px"><p style="font-size:calc(20px{entity}+{entity}2px)">'
        f"{corpus.CANARY}</p></div>",
    ):
        calls.clear()
        result = html_to_text(page)
        assert calls, "the parse stub did not run"
        assert NOTE_PARSE_FAILED not in result.notes
        assert corpus.CANARY not in result.text, page


def test_the_stub_reads_a_reference_to_a_control_as_space_without_the_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real = html_module._parse
    monkeypatch.setattr(
        html_module,
        "_parse",
        lambda source: real(re.sub(r"&#(?:x[0-9a-fA-F]+|[0-9]+);", " ", source)),
    )
    monkeypatch.setattr(html_module, "has_unmarked_controls", lambda text: False)
    assert _shown(_page("sum", "20px&#11;+&#11;2px"))


_ORDINARY = (
    '<p>It&#146;s here</p><p style="--s:14px;font-size:calc(var(--s) + 2px)">{c}</p>',
    '<p>It\x92s here &#133; &#150;</p><p style="--s:14px;font-size:calc(var(--s) + 2px)">{c}</p>',
    '<p>It&#x92;s</p><p style="--s:14px;font-size:min(30px, var(--s) + 2px)">{c}</p>',
)


@pytest.mark.parametrize("html", _ORDINARY)
def test_a_cp1252_character_elsewhere_does_not_fail_a_var_in_math(html: str) -> None:
    assert _shown(html.format(c=corpus.CANARY))


@pytest.mark.parametrize("spelling", ("&#x81;", "&#x8d;", "&#x9f;", "&#x85;"))
def test_a_c1_reference_in_a_custom_value_still_hides_in_math(spelling: str) -> None:
    assert not _shown(_page("sum", f"20px{spelling}"))
    assert not _shown(_page("own", f"20px{spelling}+{spelling}2px"))


_NEUTRAL = "x:y{ref}display:none"
_STYLE_NOT_RAW = (
    "<style/><!--</style><style>.x{{{d}}}/*-->*/</style>",
    '<style/><a title="</style><style>.x{{{d}}}/*">*/</style>',
    "<style /><!--</style><style>.x{{{d}}}/*-->*/</style>",
    "<style/><textarea></style><style>.x{{{d}}}/*</textarea>*/</style>",
    "<style/><script></style><style>.x{{{d}}}/*</script>*/</style>",
    "<script/><title></script><style>.x{{{d}}}</style>",
    "<script/><!--</script><style>.x{{{d}}}/*-->*/</style>",
    "<script/><a title='</script><style>.x{{{d}}}/*'>*/</style>",
    "<title/><!--</title><style>.x{{{d}}}/*-->*/</style>",
    "<iframe/><title></iframe><style>.x{{{d}}}</style>",
    "<noembed/><!--</noembed><style>.x{{{d}}}/*-->*/</style>",
    "<noframes/><!--</noframes><style>.x{{{d}}}/*-->*/</style>",
)


# libxml2 builds differ on a self-closed ``textarea`` or ``xmp`` (the Windows wheels: #374, as on
# main), so those are judged only where the installed one is the one the replay models.
_SELF_CLOSED_BY_BUILD = (
    "<textarea/><!--</textarea><style>.x{{{d}}}/*-->*/</style>",
    "<xmp/><!--</xmp><style>.x{{{d}}}/*-->*/</style>",
)
_BUILD_DEPENDENT = pytest.mark.skipif(
    hoisting.etree.LIBXML_VERSION[:2] != hoisting.LIBXML2_MODELLED,
    reason="a self-closed textarea or xmp is read per libxml2 build (#374)",
)


@pytest.mark.parametrize(
    "prefix",
    (
        *_STYLE_NOT_RAW,
        *(pytest.param(p, marks=_BUILD_DEPENDENT) for p in _SELF_CLOSED_BY_BUILD),
    ),
)
@pytest.mark.parametrize("ref", ("&#11;", "&#1;", "&#0;"))
def test_a_sheet_after_a_self_closed_raw_text_element_is_read_as_before(
    prefix: str, ref: str
) -> None:
    sheet = prefix.format(d=_NEUTRAL.format(ref=ref))
    assert not _shown(f'{sheet}<p class="x">{corpus.CANARY}</p>')
    assert not _shown(
        f'{sheet.replace("display:none", "font-size:0")}<p class="x">C</p>'.replace(
            "C", corpus.CANARY
        )
    )


_MATH = '<div style="font-size:2px"><p style="font-size:calc(20px {r}+{r} 2px)">{{c}}</p></div>'


@pytest.mark.parametrize(
    "html",
    (
        "<svg><script/></svg>" + _MATH.format(r="&#11;") + "<script></script>",
        "<svg><style/></svg>" + _MATH.format(r="&#11;") + "<style></style>",
        "<svg><script/></svg>" + _MATH.format(r="&#1;") + "<script></script>",
    ),
)
def test_math_after_a_self_closed_svg_script_is_read_as_before(html: str) -> None:
    assert not _shown(html.format(c=corpus.CANARY))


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


_DARK_BLOCKS = (
    "@media (prefers-color-scheme: dark){.y{color:#333}}",
    "@media (prefers-color-scheme: dark){.x{color:#333}}",
    "@media (prefers-color-scheme: dark){.x{--b:1px}}",
)


def _under_dark_block(sheet: str, value: str) -> str:
    return (
        f'<style>{sheet}</style><p class="x" style="--a:{value};font-size:calc(var(--a))">'
        f"{corpus.CANARY}</p>"
    )


@pytest.mark.parametrize("sheet", _DARK_BLOCKS)
@pytest.mark.parametrize("value", ("20px/**/+/**/2px", "20px\u00a0+\u00a02px", "20px-/**/2px"))
def test_a_dark_block_does_not_read_a_custom_property_math_the_browser_rejects(
    sheet: str, value: str
) -> None:
    assert not _shown(_under_dark_block(sheet, value))


@pytest.mark.parametrize("sheet", _DARK_BLOCKS)
def test_a_dark_block_still_reads_a_well_formed_custom_property_math(sheet: str) -> None:
    assert _shown(_under_dark_block(sheet, "20px + 2px"))


_FAILED_IN_A_LONGER_VALUE = (
    '<p style="--v:{v};color:#000;background-image:url(x.png) var(--v)">TEXT</p>',
    '<p style="--v:{v};color:#000;background:calc(var(--v) + 2px) url(x.png)">TEXT</p>',
)


@pytest.mark.parametrize("page", _FAILED_IN_A_LONGER_VALUE)
def test_a_failed_custom_property_fails_the_longer_value_it_is_part_of(page: str) -> None:
    assert "TEXT" not in html_to_text(page.format(v=",linear-gradient(#000,#000)/**/")).text


def test_a_readable_custom_property_in_a_longer_value_is_read_as_before() -> None:
    page = _FAILED_IN_A_LONGER_VALUE[0].format(v=",none")
    assert "TEXT" in html_to_text(page).text
