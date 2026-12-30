"""A custom property substituted into math is checked as the math is (T-04, #369)."""

from __future__ import annotations

import re
from typing import Any

import pytest

from mailferret.content import hoisting
from mailferret.content import html as html_module
from mailferret.content.css import (
    _MATH_CALL,
    _MATH_FUNCTIONS,
    _REFUSED,
    Scope,
    _expand,
    custom_properties,
    has_unmarked_controls,
    mark_controls_in_math,
    parse_declarations,
)
from mailferret.content.html import NOTE_PARSE_FAILED, html_to_text
from mailferret.limits import MAX_VAR_VALUE_CHARS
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
@pytest.mark.parametrize("value", ("20px/**/+/**/2px", "20px\u00a0+\u00a02px"))
def test_a_dark_block_does_not_read_a_custom_property_math_the_browser_rejects(
    sheet: str, value: str
) -> None:
    assert not _shown(_under_dark_block(sheet, value))


@pytest.mark.parametrize("sheet", _DARK_BLOCKS)
def test_a_dark_block_still_reads_a_well_formed_custom_property_math(sheet: str) -> None:
    assert _shown(_under_dark_block(sheet, "20px + 2px"))


def _small(own: str, parent: str = "") -> str:
    return f'<div style="font-size:2px;{parent}"><p style="{own}">{corpus.CANARY}</p></div>'


# An older libxml2 ends the attribute at such a reference, so the font-size never arrives; as on
# main (#374).
_CUT_AT_REFERENCE = pytest.mark.skipif(
    hoisting.etree.LIBXML_VERSION[:2] < hoisting.LIBXML2_MODELLED,
    reason="an older libxml2 ends the attribute at the reference (#374)",
)


# main shows every one of these.
@pytest.mark.parametrize(
    "page",
    (
        _small("--s:\u00a0+\u00a0;font-size:calc(20px var(--s) 2px)"),
        pytest.param(
            _small("--s:&#11;+&#11;;font-size:calc(20px var(--s) 2px)"), marks=_CUT_AT_REFERENCE
        ),
        _small("--z:\u00a0;font-size:calc(20px var(--z)+ 2px)"),
        _small("--a:20px\u2003;font-size:min(30px,var(--a) + 2px)"),
        _small("--a:20px/**/+/**/2px !important;--a:20px;font-size:calc(var(--a))"),
        _small("--a:20px;--a:20px/**/+/**/2px;font-size:calc(var(--a))"),
        _small("font-size:calc(var(--a))", "--a:20px/**/+/**/2px !important"),
        _small("--a:20px&#xa0;;--f:serif;font:calc(var(--a)) var(--f)"),
        _small("--a:20px&#xa0;;font:var(--a)/calc(var(--a)) serif"),
        _small("--a:20px&#xa0;;font-size:calc(var(--a, 3px))"),
    ),
)
def test_an_unreadable_value_substituted_into_math_hides(page: str) -> None:
    assert not _shown(page)


# Shown on main too: no var() written inside math reads an unreadable value here.
@pytest.mark.parametrize(
    "declarations",
    (
        "--a:20px&#xa0;;font-size:var(--a)",
        "--a:14px/**/;--w:calc(100% - 20px) /* gutter */;font-size:var(--a);width:var(--w)",
        "--c:#333 /* primary-text */;color:var(--c)",
        "--w:bold&#xa0;;--s:14px;font:var(--w) calc(var(--s))/2 serif",
        "--s:14px;--f:sans-serif /* stack */;font:calc(var(--s) + 2px) var(--f)",
        "--s:14px;--f:sans-serif /* stack */;font:var(--f) calc(var(--s))",
        "--s:14px;--f:sans-serif /* stack */;font:calc(var(--s) + 2px)/1.5 'Arial', var(--f)",
    ),
)
def test_an_unreadable_value_outside_math_is_read_as_on_main(declarations: str) -> None:
    assert _shown(_small(declarations))


# Both hidden on main: no chains.
@pytest.mark.parametrize(
    "declarations",
    (
        "--a:20px&#xa0;;--b:var(--a);font-size:calc(var(--b))",
        "--a:20px&#xa0;;font-size:calc(var(--m, var(--a)))",
    ),
)
def test_an_unreadable_value_reached_indirectly_stays_hidden(declarations: str) -> None:
    assert not _shown(_small(declarations))


# Hidden on main too: no browser knows the function, so the parent's size stays.
@pytest.mark.parametrize("name", ("-calc", "-min"))
def test_an_unknown_math_like_function_does_not_read_a_size(name: str) -> None:
    style = f"--a:20px&#xa0;;font-size:{name}(var(--a))"
    assert not _shown(f'<div style="font-size:0"><p style="{style}">{corpus.CANARY}</p></div>')


_GRADIENT = "linear-gradient(#000,#000)"
_IMAGE_ONLY = "background-image:var(--v)"


def _painted(value: str, rest: str = _IMAGE_ONLY + ";background-color:#fff") -> str:
    return f'<p style="--v:{value};color:#000;{rest}">{corpus.CANARY}</p>'


# (page, shown), each as main reads it: an unreadable value outside math must not be lost on the
# way to a later declaration.
_AS_ON_MAIN = (
    (_painted(f"{_GRADIENT}/**/"), False),
    (_painted(_GRADIENT), False),
    (_painted("linear-gradient(#fff,#fff)/**/"), True),
    (_painted(f"{_GRADIENT}/**/", "background-color:#fff;" + _IMAGE_ONLY), False),
    (_painted(f"url(x.png),{_GRADIENT}/**/"), False),
    (_painted(f"url('a&nbsp;b'),{_GRADIENT}"), False),
    (
        f'<div style="--v:{_GRADIENT}/**/"><p style="color:#000;{_IMAGE_ONLY};'
        f'background-color:#fff">{corpus.CANARY}</p></div>',
        False,
    ),
    (_painted(f",{_GRADIENT}/**/", "background-image:url(x.png) var(--v)"), False),
    (_painted(f",{_GRADIENT}", "background-image:url(x.png) var(--v)"), False),
    (_painted(",none", "background-image:url(x.png) var(--v)"), True),
    (
        _painted(
            "linear-gradient(#000,rgb(calc(0/**/) 0 0))",
            f"background-image:{_GRADIENT},var(--v);background-color:#fff",
        ),
        False,
    ),
)


@pytest.mark.parametrize(("page", "shown"), _AS_ON_MAIN)
def test_an_unreadable_image_outside_math_is_read_as_on_main(page: str, shown: bool) -> None:
    assert _shown(page) is shown


def test_a_math_function_in_a_longer_value_hides_with_an_unreadable_value() -> None:
    """main shows it."""
    rest = "background:calc(var(--v) + 2px) url(x.png)"
    assert not _shown(_painted(f",{_GRADIENT}/**/", rest))


def _scope(declarations: str) -> Scope:
    normal, _ = custom_properties(parse_declarations(declarations)[0])
    return Scope.root().child(normal)


@pytest.mark.parametrize(
    "value",
    (
        'calc(var(--m,")") + var(--a))',
        "calc(var(--m,')') var(--a))",
        "calc(var(--m,{)}) + var(--a))",
        "calc(var(--m,[)]) + var(--a))",
        'max(var(--m,")"),var(--a))',
        'calc(")" var(--a))',
        '"calc(" var(--a)',
    ),
)
def test_a_parenthesis_in_a_string_or_block_does_not_end_the_math(value: str) -> None:
    assert _expand(value, _scope("--m:1px;--a:2px\u00a0")) == _REFUSED
    assert _expand(value, _scope("--m:1px;--a:2px")) not in (None, _REFUSED)


@pytest.mark.parametrize(
    ("value", "expanded"),
    (
        ("var(--a) calc(1px)", "2px calc(1px)"),
        ("calc(1px) var(--a)", "calc(1px) 2px"),
        ('calc(1px) "x" var(--a)', 'calc(1px) "x" 2px'),
        ('var(--a) "calc("', '2px "calc("'),
    ),
)
def test_a_var_outside_math_reads_an_unreadable_value(value: str, expanded: str) -> None:
    assert _expand(value, _scope("--a:2px\u00a0")) == expanded


@pytest.mark.parametrize("length", (254, 255, 256, 257))
def test_the_mark_does_not_count_against_the_value_limit(length: int) -> None:
    value = "a" * length
    expected = value if length <= MAX_VAR_VALUE_CHARS else None
    assert _expand("var(--a)", _scope(f"--a:{value}")) == expected
    assert _expand("var(--a)", _scope(f"--a:{value}\u00a0")) == expected


@pytest.mark.parametrize("prefix", ("", "-webkit-", "-moz-"))
@pytest.mark.parametrize("name", sorted(_MATH_FUNCTIONS))
def test_every_computed_math_function_is_a_math_span(prefix: str, name: str) -> None:
    assert _MATH_CALL.match(f"{prefix}{name}(")


def test_expanding_an_unreadable_value_is_linear() -> None:
    scope = _scope("--z:\u00a0")
    assert_scales_linearly(
        lambda count: _expand("var(--z)" * count + "min()" * count, Scope.root().child(scope.own)),
        1000,
        8000,
    )


_BEHIND = '<p style="--m:0px;--a:{a};color:#000;{declaration};background-color:#fff">TEXT</p>'
_CONTROL_ELSEWHERE = "<style>/*\x0b*/</style>"
_SHORTHAND = "background:linear-gradient(#000,#000) calc(var(--a) + 0px) 0"
_IMAGE = "background-image:linear-gradient(#000 calc(var(--a) + 10%),#000)"


# main hides every one: a failed image or shorthand must not be lost to the later colour.
@pytest.mark.parametrize(
    "page",
    (
        _BEHIND.format(a="-0px /* c */", declaration=_SHORTHAND),
        _BEHIND.format(a="-0px /* c */", declaration=_IMAGE),
        _CONTROL_ELSEWHERE + _BEHIND.format(a="0px", declaration=_SHORTHAND),
        _CONTROL_ELSEWHERE + _BEHIND.format(a="0px", declaration=_IMAGE),
        _BEHIND.format(
            a="0px",
            declaration="background:linear-gradient(#000,#000) calc(var(--m,'x') + 0px) 0/**/",
        ),
    ),
)
def test_a_later_declaration_does_not_undo_an_image_behind_the_text(page: str) -> None:
    assert "TEXT" not in html_to_text(page).text


@pytest.fixture(params=("installed", "unmodelled"))
def either_reading(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """With the source replay as installed, and distrusted."""
    if request.param == "unmodelled":
        monkeypatch.setattr(hoisting, "LIBXML2_MODELLED", (0, 0))


_REFUSING = "--a:-1px/**/;width:calc(100% - var(--a))"
# libxml2 closes the ``<b>`` for the stray ``<td>``; a browser ignores it and keeps TEXT inside.
_HELD_OPEN = "<div><i style='{first}'>x</div><b style='{second}'><td>TEXT"


@pytest.mark.usefixtures("either_reading")
@pytest.mark.parametrize(
    "page",
    (
        *(
            _HELD_OPEN.format(first=_REFUSING, second=second)
            for second in ("display:none", "font-size:0", "visibility:hidden", "color:#fff")
        ),
        "<p>&#11;</p>"
        + _HELD_OPEN.format(first="--a:1px;width:calc(100% - var(--a))", second="display:none"),
        _HELD_OPEN.format(first="display:none", second="display:none"),
    ),
)
def test_what_a_browser_keeps_in_an_element_inside_a_hiding_reopened_one_is_hidden(
    page: str,
) -> None:
    assert "TEXT" not in html_to_text(page).text


@pytest.mark.usefixtures("either_reading")
@pytest.mark.parametrize("first", (_REFUSING, "display:none"))
def test_an_element_skipped_after_a_hidden_one_held_open_is_opened_again(first: str) -> None:
    page = f"<div><span style='{first}'><td>y</td><i style='display:none'><p>y</p></div><p>TEXT"
    assert "TEXT" not in html_to_text(page).text
