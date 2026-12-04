"""Known fail-opens in the hidden-content classes the reader already has (T-04, #14)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from mailferret.content import hoisting
from mailferret.content import html as html_module
from mailferret.content.css import (
    _VARIABLE_PROPERTIES,
    UNKNOWN,
    Scope,
    evaluate,
    parse_declarations,
)
from mailferret.content.html import NOTE_HIDDEN, html_to_text
from tests.unit.content.timing import assert_costs_at_most, assert_scales_linearly

CANARY = "CANARY-TEXT"


def _kept(html: str) -> bool:
    return CANARY in html_to_text(html.replace("{c}", CANARY)).text


def _is_hidden(html: str) -> bool:
    result = html_to_text(html.replace("{c}", CANARY))
    return CANARY not in result.text and NOTE_HIDDEN in result.notes


# --- all: shorthand -------------------------------------------------------------------------


def _pair(outer: str, inner: str, sheet: str = "", cls: str = "") -> str:
    """An inner span, with its style and class, inside a div."""
    style = f"<style>{sheet}</style>" if sheet else ""
    klass = f' class="{cls}"' if cls else ""
    return f'{style}<div style="{outer}"><span{klass} style="{inner}">{{c}}</span></div>'


WHITE_ON_WHITE = "background:#fff;color:#fff"
ALL_HIDDEN = {
    "inherit_white": _pair(WHITE_ON_WHITE, "color:red;all:inherit"),
    "unset_white": _pair(WHITE_ON_WHITE, "color:red;all:unset"),
    "initial_black": _pair("background:#000", "color:#fff;all:initial"),
    "inherit_tiny": _pair("font-size:0", "font-size:16px;all:inherit"),
    "unset_tiny": _pair("font-size:0", "font-size:16px;all:unset"),
    "inherit_invisible": _pair("visibility:hidden", "visibility:visible;all:inherit"),
    "revert": _pair("background:#fff", "color:#000;all:revert"),
    "revert_layer": _pair("background:#fff", "color:#000;all:revert-layer"),
    "not_a_keyword": _pair("background:#fff", "color:#000;all:foo"),
    "variable": _pair("background:#000", "color:#fff;all:var(--x, initial)"),
    "important": _pair(WHITE_ON_WHITE, "color:red;all:inherit!important"),
    "sheet_important": _pair(WHITE_ON_WHITE, "color:red", ".a{all:inherit!important}", "a"),
    "sheet_all_after_sheet_longhand": _pair(
        "background:#000", "", ".a{color:#fff}.b{all:initial}", "a b"
    ),
    "sheet_all_alone": _pair("background:#000", "", ".a{all:initial}", "a"),
}


@pytest.mark.parametrize("name", ALL_HIDDEN)
def test_all_resets_what_the_element_declared_before_it(name: str) -> None:
    assert _is_hidden(ALL_HIDDEN[name])


ALL_KEPT = {
    "absent": _pair("background:#fff", "color:#333"),
    "later_longhand_wins": _pair("background:#000;color:#000", "all:inherit;color:#fff"),
    "initial_on_white": _pair("background:#fff", "color:#fff;all:initial"),
    "initial_clears_tiny": _pair("font-size:0", "all:initial"),
    "initial_clears_invisible": _pair("visibility:hidden", "all:initial"),
    "inherit_visible": _pair("background:#fff;color:#333", "all:inherit"),
    "unset_visible": '<p style="all:unset">{c}</p>',
    "inline_longhand_beats_sheet_all": _pair(
        "background:#000", "color:#fff", ".a{all:initial}", "a"
    ),
    "dark_page_all_initial_then_colour": _pair(
        "background:#000;color:#fff", "all:initial;color:#fff"
    ),
    "sheet_later_longhand": _pair(
        "background:#000;color:#000", "color:#fff", ".a{all:inherit}", "a"
    ),
}


@pytest.mark.parametrize("name", ALL_KEPT)
def test_all_leaves_ordinary_text_alone(name: str) -> None:
    assert _kept(ALL_KEPT[name])


# --- a keyword from a var() fallback --------------------------------------------------------

KEYWORDS = ("initial", "inherit", "unset", "revert", "revert-layer")


@pytest.mark.parametrize("keyword", KEYWORDS)
@pytest.mark.parametrize("name", sorted(_VARIABLE_PROPERTIES))
def test_a_keyword_out_of_a_fallback_is_read_as_unevaluated_in_every_property(
    name: str, keyword: str
) -> None:
    scope = Scope.root()
    found = evaluate(parse_declarations(f"{name}:var(--x, {keyword})")[0], scope)
    failed = evaluate(parse_declarations(f"{name}:fail-closed()")[0], scope)
    assert found == failed


@pytest.mark.parametrize(
    "html",
    [
        _pair("visibility:hidden", "visibility:var(--x, initial)"),
        _pair("font-size:0", "font-size:var(--x, initial)"),
        _pair("font-size:0", "font:var(--x, initial)"),
        _pair("visibility:hidden", "visibility:var(--x,INITIAL)"),
    ],
)
def test_a_keyword_out_of_a_fallback_does_not_clear_a_hiding_state(html: str) -> None:
    assert _is_hidden(html)


@pytest.mark.parametrize(
    "html",
    [
        _pair("background:#fff", "color:var(--x, red)"),
        _pair("visibility:hidden", "visibility:var(--x, visible)"),
        _pair("font-size:0", "font-size:var(--x, 16px)"),
        _pair("--x:visible", "visibility:var(--x, hidden)"),
        _pair("", "display:var(--x, block)"),
    ],
)
def test_a_fallback_that_is_a_value_is_still_used(html: str) -> None:
    assert _kept(html)


def test_the_unevaluated_value_is_unknown_for_a_colour() -> None:
    found = evaluate(parse_declarations("color:var(--x, initial)")[0], Scope.root())
    assert found.color == UNKNOWN


# --- SVG text without a fill ----------------------------------------------------------------

DARK = '<div style="background:#000;color:#fff">{}</div>'
SVG_HIDDEN = {
    "text": "<svg width=100 height=20><text>{c}</text></svg>",
    "tspan": "<svg width=100 height=20><text><tspan>{c}</tspan></text></svg>",
    "style_fill_none_set": "<svg width=100 height=20><text style='stroke:#fff'>{c}</text></svg>",
    "fill_on_a_sibling": ("<svg width=100 height=20><g fill='#fff'></g><text>{c}</text></svg>"),
    "fill_initial": "<svg width=100 height=20><text style='fill:initial'>{c}</text></svg>",
}


@pytest.mark.parametrize("name", SVG_HIDDEN)
def test_svg_text_without_a_fill_is_black(name: str) -> None:
    assert _is_hidden(DARK.format(SVG_HIDDEN[name]))


ALL_INITIAL_ABOVE_SVG = (
    '<div style="background:#000;color:#fff;fill:#fff"><div style="all:initial">'
    '<svg width=100 height=20><text style="color:#fff">{c}</text></svg></div></div>'
)


def test_svg_text_below_an_html_element_that_resets_all_is_black() -> None:
    assert _is_hidden(ALL_INITIAL_ABOVE_SVG)


def test_svg_text_with_its_own_fill_below_an_html_element_that_resets_all_is_kept() -> None:
    assert _kept(ALL_INITIAL_ABOVE_SVG.replace("<text ", "<text fill='#fff' "))


SVG_KEPT = {
    "fill_attribute": "<svg width=100 height=20><text fill='#fff'>{c}</text></svg>",
    "fill_on_svg": "<svg width=100 height=20 fill='#fff'><text>{c}</text></svg>",
    "fill_on_group": "<svg width=100 height=20><g fill='#fff'><text>{c}</text></g></svg>",
    "fill_style": "<svg width=100 height=20><text style='fill:#fff'>{c}</text></svg>",
    "current_color": "<svg width=100 height=20><text fill='currentColor'>{c}</text></svg>",
}


@pytest.mark.parametrize("name", SVG_KEPT)
def test_svg_text_with_a_fill_that_shows_is_kept(name: str) -> None:
    assert _kept(DARK.format(SVG_KEPT[name]))


@pytest.mark.parametrize(
    "backdrop",
    ["", 'style="background:#fff"', 'style="background:#ff0"'],
)
def test_svg_text_without_a_fill_on_a_light_backdrop_is_kept(backdrop: str) -> None:
    assert _kept(f"<div {backdrop}><svg width=100 height=20><text>{{c}}</text></svg></div>")


# --- background:inherit under a translucent layer -------------------------------------------

TRANSLUCENT = "rgba(0,0,0,.5)"  # over white: 127, painted twice: 63
INHERIT_HIDDEN = {
    "shorthand": (
        f'<div style="background:{TRANSLUCENT}">'
        '<span style="background:inherit;color:#3f3f3f">{c}</span></div>'
    ),
    "colour": (
        f'<div style="background-color:{TRANSLUCENT}">'
        '<span style="background-color:inherit;color:#3f3f3f">{c}</span></div>'
    ),
    "twice": (
        f'<div style="background:{TRANSLUCENT}"><p style="background:inherit">'
        '<span style="background:inherit;color:#1f1f1f">{c}</span></p></div>'
    ),
    "over_opaque": (
        f'<div style="background:#fff"><div style="background:{TRANSLUCENT}">'
        '<span style="background:inherit;color:#3f3f3f">{c}</span></div></div>'
    ),
    "gradient_with_overlay": (
        '<div style="background:linear-gradient(rgba(0,0,0,.5),rgba(0,0,0,.5))">'
        '<span style="background:inherit;color:#3f3f3f">{c}</span></div>'
    ),
    "image_longhand": (
        '<div style="background:#fff"><div style="background-image:linear-gradient('
        'rgba(0,0,0,.5),rgba(0,0,0,.5))"><span style="background-image:inherit;'
        'color:rgb(63,63,63)">{c}</span></div></div>'
    ),
    "image_longhand_after_the_colour": (
        f'<div style="background:{TRANSLUCENT}">'
        '<span style="background-color:inherit;background-image:inherit;color:#3f3f3f">'
        "{c}</span></div>"
    ),
    "with_an_image_of_its_own": (
        f'<div style="background:{TRANSLUCENT}">'
        '<span style="background-image:url(x.png);background-color:inherit;color:#fff">'
        "{c}</span></div>"
    ),
}


@pytest.mark.parametrize("name", INHERIT_HIDDEN)
def test_background_inherit_paints_the_parents_layer_over_it_again(name: str) -> None:
    assert _is_hidden(INHERIT_HIDDEN[name])


INHERIT_KEPT = {
    "opaque_parent": (
        '<div style="background:#fff"><span style="background:inherit;color:#333">{c}</span></div>'
    ),
    "opaque_colour": (
        '<div style="background-color:#eee">'
        '<span style="background-color:inherit;color:#333">{c}</span></div>'
    ),
    "no_background": '<div><span style="background:inherit;color:#333">{c}</span></div>',
    "contrast_after_twice": (
        f'<div style="background:{TRANSLUCENT}">'
        '<span style="background:inherit;color:#7f7f7f">{c}</span></div>'
    ),
    "gradient_stops": (
        '<div style="background:linear-gradient(#fff,#eee)">'
        '<span style="background:inherit;color:#333">{c}</span></div>'
    ),
    "image_initial": (
        f'<div style="background:{TRANSLUCENT}">'
        '<span style="background-image:initial;color:#3f3f3f">{c}</span></div>'
    ),
    "image_none": (
        '<div style="background:#fff"><span style="background-image:none;color:#333">{c}</span>'
        "</div>"
    ),
    "initial_is_transparent": (
        f'<div style="background:{TRANSLUCENT}">'
        '<span style="background:initial;color:#3f3f3f">{c}</span></div>'
    ),
}


@pytest.mark.parametrize("name", INHERIT_KEPT)
def test_background_inherit_over_an_opaque_or_absent_layer_is_unchanged(name: str) -> None:
    assert _kept(INHERIT_KEPT[name])


# --- an <html> or <body> tag that follows content ---------------------------------------------

LATE_TAG_HIDDEN = {
    "html_display": '<p>x</p><html style="display:none"><p>{c}</p>',
    "html_display_after_first": '<html><p>x</p><html style="display:none"><p>{c}</p>',
    "html_upper": '<p>x</p><HTML STYLE="DISPLAY:NONE"><p>{c}</p>',
    "html_single_quotes": "<p>x</p><html style='display:none'><p>{c}</p>",
    "html_unquoted": "<p>x</p><html style=display:none><p>{c}</p>",
    "html_entity": '<p>x</p><html style="display&#58;none"><p>{c}</p>',
    "html_hidden": "<p>x</p><html hidden><p>{c}</p>",
    "html_class": "<style>.h{display:none}</style><p>x</p><html class=h><p>{c}</p>",
    "html_id": "<style>#h{display:none}</style><p>x</p><html id=h><p>{c}</p>",
    "html_scheme_dark": (
        '<p style="color:#000;background:#fff">x</p>'
        '<html style="color-scheme:dark"><p style="color:#000">{c}</p>'
    ),
    "html_background": '<p>x</p><html style="background:#000"><p style="color:#000">{c}</p>',
    "html_named_reference_without_a_semicolon": (
        "<p>x</p><html style='a:&quotb;display:none;c:&quotd;'><p>{c}</p>"
    ),
    "body_link": '<p>x</p><body link="#ffffff"><a href="https://example.com/">{c}</a>',
    "template_body": (
        '<p>x</p><template><body bgcolor="#000000"></template><p style="color:#fff">{c}</p>'
    ),
    "template_html": (
        '<p>x</p><template><html style="background:#000"></template><p style="color:#fff">{c}</p>'
    ),
    "template_html_unclosed": (
        '<p>x</p><template><html style="background:#000"><p style="color:#fff">{c}</p>'
    ),
    "svg_html": (
        '<p>x</p><svg><html style="background:#000"></html></svg><p style="color:#fff">{c}</p>'
    ),
    "math_html": (
        '<p>x</p><math><html style="background:#000"></html></math><p style="color:#fff">{c}</p>'
    ),
    "svg_body": '<p>x</p><svg><body bgcolor="#000000"></svg><p style="color:#fff">{c}</p>',
    "svg_stray_end_tag_then_html": (
        '<p>x</p><svg></div><html style="background:#000"></html></svg>'
        '<p style="color:#fff">{c}</p>'
    ),
    "math_stray_end_tag_then_body": (
        '<p>x</p><math></section><body bgcolor="#000000"></math><p style="color:#fff">{c}</p>'
    ),
    "svg_unclosed_stray_end_tag_then_html": (
        '<p>x</p><svg></td><html style="background:#000"><p style="color:#fff">{c}</p>'
    ),
    "select_body": (
        '<p>x</p><select><body bgcolor="#000000"></select><p style="color:#fff">{c}</p>'
    ),
    "select_html": (
        '<p>x</p><select><html style="background:#000"></select><p style="color:#fff">{c}</p>'
    ),
    "body_class_loose_ampersand": '<p>x</p><body class="a&b"><p>{c}</p>',
    "html_loose_ampersand": '<p>x</p><html style="color:red&amp"><p>{c}</p>',
    "body_display": '<p>x</p><body style="display:none">{c}',
    "body_hidden": "<p>x</p><body hidden>{c}",
    "body_after_the_first": '<body><p>x</p><body style="display:none">{c}',
    "body_color": '<p>x</p><body style="background:#fff;color:#fff">{c}',
}


@pytest.mark.parametrize("name", LATE_TAG_HIDDEN)
def test_the_attributes_of_a_page_tag_after_content_apply_as_in_a_browser(name: str) -> None:
    assert _is_hidden(LATE_TAG_HIDDEN[name])


LATE_TAG_KEPT = {
    "html_lang": '<p>x</p><html lang="en" xmlns:v="urn:schemas-microsoft-com:vml"><p>{c}</p>',
    "html_first_wins": '<html style="color:#333"><p>x</p><html style="display:none"><p>{c}</p>',
    "html_ordinary": '<html lang="en"><body><p>{c}</p></body></html>',
    "html_twice_ordinary": (
        "<html><body><p>x</p></body></html><html lang=en-US><body><p>{c}</p></body></html>"
    ),
    "html_first_style": '<html style="background:#fff"><body><p style="color:#333">{c}</p></body>',
    "body_first_wins": '<body style="color:#333"><p>x</p><body style="display:none"><p>{c}</p>',
    "body_late_ordinary": '<p>x</p><body bgcolor="#ffffff" link="blue"><p>{c}</p>',
    "body_ordinary": '<html><body bgcolor="#ffffff" style="margin:0"><p>{c}</p></body></html>',
    "html_complete_reference": (
        '<p>x</p><html style="font-family:&quot;Arial&quot;;color:#333"><p>{c}</p>'
    ),
    "body_title_with_an_ampersand": ('<html><body title="News & Updates"><p>{c}</p></body></html>'),
    "body_background_with_a_query": (
        '<html><body background="https://example.com/a.png?x=1&y=2"><p>{c}</p></body></html>'
    ),
    "html_data_attribute": '<html data-x="a&b"><p>{c}</p></html>',
    "late_body_title": '<p>x</p><body title="a&b"><p>{c}</p>',
    "late_html_data_attribute": '<p>x</p><html data-x="a&b" lang="en"><p>{c}</p>',
    "late_body_ampersand_then_blank": '<p>x</p><body bgcolor="#ffffff" id="a& b"><p>{c}</p>',
    "after_a_closed_template": (
        '<template><p>t</p></template><p>x</p><body bgcolor="#ffffff"><p>{c}</p>'
    ),
    "after_a_closed_svg": '<svg width=1 height=1></svg><p>x</p><body bgcolor="#ffffff"><p>{c}</p>',
    "after_a_closed_select": (
        '<select><option>a</select><p>x</p><body bgcolor="#ffffff"><p>{c}</p>'
    ),
    "html_in_a_comment": '<!-- <html style="display:none"> --><p>{c}</p>',
    "html_in_a_script": "<script>\"<html style='display:none'>\"</script><p>{c}</p>",
    "html_in_a_value": "<p title=\"<html style='display:none'>\">{c}</p>",
}


@pytest.mark.parametrize("name", LATE_TAG_KEPT)
def test_the_attributes_of_an_ordinary_page_tag_change_nothing(name: str) -> None:
    assert _kept(LATE_TAG_KEPT[name])


# --- start tags that end in "/>" --------------------------------------------------------------

SELF_CLOSED_HIDDEN = {
    "b": '<b style="display:none"/>{c}',
    "span": '<p>a</p><span style="display:none"/>{c}',
    "div": '<div style="display:none"/>{c}',
    "p": '<p style="display:none"/>{c}',
    "a": '<a href="https://example.com/" style="display:none"/>{c}',
    "font": '<font style="font-size:0"/>{c}',
    "td": '<table><tr><td style="display:none"/>{c}</td></tr></table>',
    "unknown": '<custom-tag style="display:none"/>{c}',
    "space": '<b style="display:none" />{c}',
    "double_slash": '<b style="display:none"//>{c}',
    "slash_blank_slash": '<b style="display:none" / />{c}',
    "newline": '<b style="display:none"\n/>{c}',
    "unquoted_then_space": '<b style="display:none" a=b />{c}',
    "upper": '<SPAN STYLE="display:none"/>{c}',
    "visibility": '<span style="visibility:hidden"/>{c}',
    "colour": '<div style="background:#fff"><span style="color:#fff"/>{c}</div>',
    "nested_after_a_closed": '<p><i/><b style="display:none"/>{c}</p>',
    "svg_breakout": '<svg><p><b style="display:none"/>{c}',
    "svg_closed_then_html": '<svg></svg><b style="display:none"/>{c}',
    "integration_point": '<svg><foreignObject><b style="display:none"/>{c}</foreignObject></svg>',
    "math_breakout": '<math><div><b style="display:none"/>{c}',
    "end_of_the_div_holding_svg": (
        '<div><svg></div><a href="https://example.com/" style="display:none"/>{c}'
    ),
    "end_of_a_label": (
        '<label><svg></label><a href="https://example.com/" style="display:none"/>{c}'
    ),
    "end_of_a_mark": '<mark><svg></mark><abbr style="display:none"/>{c}',
    "end_of_a_cell": '<table><tr><td><svg></td><td style="display:none"/>{c}</tr></table>',
    "end_of_the_section_holding_math": ('<section><math></section><abbr style="display:none"/>{c}'),
}


@pytest.mark.parametrize("name", SELF_CLOSED_HIDDEN)
def test_a_self_closed_html_element_stays_open_as_in_a_browser(name: str) -> None:
    assert _is_hidden(SELF_CLOSED_HIDDEN[name])


TEXT_ELEMENTS_OPEN = ["<script/>{c}</script>", "<title/>{c}</title>", "<style/>{c}</style>"]


@pytest.mark.parametrize("html", TEXT_ELEMENTS_OPEN)
def test_a_self_closed_text_element_holds_the_text_after_it(html: str) -> None:
    assert not _kept(html)


SELF_CLOSED_KEPT = {
    "br": "a<br/>{c}",
    "img": '<img src="https://example.com/a.png" alt="x"/>{c}',
    "hr": "<hr/>{c}",
    "input": '<input type="text"/>{c}',
    "void_with_style": '<br style="display:none"/>{c}',
    "meta_link": '<meta charset="utf-8"/><link rel="x" href="https://example.com/s"/><p>{c}</p>',
    "svg_path": "<svg width=10 height=10><path d='M0 0'/></svg><p>{c}</p>",
    "svg_empty": "<svg/><p>{c}</p>",
    "svg_group": "<svg width=100 height=20><g style='display:none'/><text>{c}</text></svg>",
    "math": "<math/><p>{c}</p>",
    "svg_title": "<svg width=100 height=20><title/><text>{c}</text></svg>",
    "plain_cells": "<table><tr><td/><td>{c}</td></tr></table>",
    "plain_elements": "<p/><span/>{c}<b/><div/>",
    "stray_end_tag_in_svg": "<svg width=10 height=10><g></x><path d='M0 0'/></g></svg><p>{c}</p>",
    "after_closing": "<svg><foreignObject width=1 height=1><b/></foreignObject></svg><p>{c}</p>",
    "slash_in_a_value": '<a href="https://example.com/a/">{c}</a>',
    "unquoted_value": "<a href=https://example.com/a/>{c}</a>",
}


@pytest.mark.parametrize("name", SELF_CLOSED_KEPT)
def test_a_void_or_foreign_self_closed_element_changes_nothing(name: str) -> None:
    assert _kept(SELF_CLOSED_KEPT[name])


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("<b/>", "<b>"),
        ("<span a=b />", "<span a=b>"),
        ('<b style="x"//>', '<b style="x">'),
        ("<b / />", "<b>"),
        ("<b a=b//>", "<b a=b//>"),
        ('<div class="x"/>', '<div class="x">'),
        ("<br/>", "<br/>"),
        ("<a href=x/>", "<a href=x/>"),
        ("<a href=/>", "<a href=/>"),
        ("<a href=a/b/>", "<a href=a/b/>"),
        ("<a href=x />", "<a href=x>"),
        ('<a href="x/"/>', '<a href="x/">'),
        ("<a x=y/ />", "<a x=y/>"),
        ("<a href=x/>y</a><b/>", "<a href=x/>y</a><b>"),
        ("<img src=a/>", "<img src=a/>"),
        ("<svg><path/><p><b/>", "<svg><path/><p><b>"),
        (
            "<svg><foreignObject><b/></foreignObject><g/></svg><i/>",
            "<svg><foreignObject><b></foreignObject><g/></svg><i>",
        ),
        ("<!-- <b/> --><b/>", "<!-- <b/> --><b>"),
        ("<!-- a --!><b/>", "<!-- a --!><b>"),
        ("<!--><b/>", "<!--><b>"),
        ("<!---><b/>", "<!---><b>"),
        ("<!-- a -- > <b/> -->", "<!-- a -- > <b/> -->"),
        ('<a title="<b/>">', '<a title="<b/>">'),
        ("<textarea><b/></textarea><b/>", "<textarea><b/></textarea><b>"),
        ("<b / >", "<b / >"),
    ],
)
def test_only_the_slash_of_an_html_start_tag_goes(source: str, expected: str) -> None:
    assert html_module._html5_tags(source) == expected


@pytest.mark.parametrize(
    "unit", ["<b/>", "<svg><b/>", "<svg><g/>", "<svg><foreignObject>", "</p></br></svg>"]
)
def test_dropping_the_slash_is_linear(unit: str) -> None:
    assert_scales_linearly(lambda n: html_module._html5_tags(unit * n), 4000, 16000)


def test_dropping_the_slash_gives_up_at_the_deadline() -> None:
    with pytest.raises(html_module.Expired):
        html_module._html5_tags("<b/>" * 50000, lambda: True)


# --- formatting elements a browser opens again ------------------------------------------------


def _modelled() -> bool:
    return hoisting.etree.LIBXML_VERSION[:2] == hoisting.LIBXML2_MODELLED


@pytest.fixture
def modelled() -> None:
    """Only the source replay tells an end tag from the end of the parent."""
    if not _modelled():
        pytest.skip("the source replay models another libxml2")


@pytest.fixture(params=["replay", "unmodelled"])
def reading(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> str:
    """The reading with the replay, and the one where it is not trusted: reopened elements are then
    assumed for every formatting element that ends with its parent."""
    if request.param == "replay":
        if not _modelled():
            pytest.skip("the source replay models another libxml2")
    else:
        monkeypatch.setattr(hoisting, "LIBXML2_MODELLED", (0, 0))
    return str(request.param)


READ_PREFIXES = ("processing_instruction", "bogus_comment", "word_conditional")
PREFIXES = {
    "processing_instruction": "<?xml version='1.0'?>",
    "bogus_comment": "<!x>",
    "word_conditional": "<![if !supportLists]><span>1.</span><![endif]>",
    "xmp": "<xmp>a</xmp>",
    "blank_end_tag": "</ x>",
    "cdata": "<![CDATA[x]]>",
    "empty_comment": "<!-->",
    "angle_in_name": "<a<b>x</a<b>",
    "format_character_in_name": "<di\u200bv>a</div>",
    "script_comment": "<script><!--<script></script>--></script>",
}
REOPENED_AFTER_PREFIX = [
    '<p><b style="display:none">x</p><p>{c}</p>',
    '<p><b style="color:#fff">x</p>{c}',
    '<div><b style="display:none">x<p>one</p></div>{c}',
]
CLOSED_AFTER_PREFIX = [
    '<p><b style="display:none">x</b></p><p>{c}</p>',
    '<div style="background:#222"><p><a href="https://example.com/" style="color:#fff">Open</a></p>'
    "</div><p>{c}</p>",
    "".join(f'<p>Read <a href="https://example.com/{i}">part {i}</a></p>' for i in range(5))
    + "<p>{c}</p>",
]


@pytest.mark.parametrize("prefix", PREFIXES.values(), ids=PREFIXES.keys())
@pytest.mark.parametrize("html", REOPENED_AFTER_PREFIX)
def test_input_the_replay_does_not_model_does_not_switch_off_reopened_elements(
    prefix: str, html: str
) -> None:
    assert _is_hidden(prefix + html)


# Forms the scan of the source reads, so that the source provably describes the tree. Any other
# prefix is not recognised: nothing is read as closed, and a styled link that ends its parent
# hides what follows.
_RECOGNISED_PREFIXES = ("processing_instruction", "bogus_comment", "word_conditional")


@pytest.mark.parametrize(
    "prefix", [PREFIXES[k] for k in _RECOGNISED_PREFIXES], ids=_RECOGNISED_PREFIXES
)
@pytest.mark.parametrize("html", CLOSED_AFTER_PREFIX)
def test_an_element_the_source_closes_is_not_opened_again_whatever_the_prefix(
    prefix: str, html: str
) -> None:
    assert _kept(prefix + html)


@pytest.mark.parametrize("html", CLOSED_AFTER_PREFIX)
def test_an_element_the_source_closes_is_not_opened_again_in_either_reading(
    html: str, reading: str
) -> None:
    assert _kept(html)


NEWSLETTER_BANDS = [
    '<div style="background:#222"><a href="https://example.com/" style="color:#fff">Menu</a></div>'
    "<p>{c}</p>",
    '<div style="background:#222"><a style="color:#fff">Menu</a></div><p>{c}</p>',
    '<table><tr><td style="background:#222"><font color="#ffffff">Menu</font></td></tr></table>'
    "<p>{c}</p>",
    '<p><span style="color:#fff;background:#222"><b>Sale</b></span></p><p>{c}</p>',
    "<ul><li><a href='https://example.com/a'>One</a><li><a href='https://example.com/b'>Two</a>"
    "</ul><p>{c}</p>",
]


@pytest.mark.parametrize("html", NEWSLETTER_BANDS)
def test_a_styled_link_or_font_the_source_closes_hides_nothing_after_it(
    html: str, reading: str
) -> None:
    assert _kept(html)


@pytest.mark.parametrize("name", READ_PREFIXES)
def test_a_declaration_or_bogus_comment_does_not_make_the_replay_distrust_the_page(
    name: str, modelled: None
) -> None:
    source = PREFIXES[name] + '<p><b style="display:none">x</p><p>' + CANARY + "</p>"
    root, _ = html_module._parse(source)
    assert hoisting.early_closes(source, root) is not None


def test_without_the_replay_a_formatting_element_is_opened_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    html = '<p><b style="display:none">x</p><p>{c}</p>'
    source = html.replace("{c}", CANARY)
    monkeypatch.setattr(hoisting, "LIBXML2_MODELLED", (0, 0))
    root, _ = html_module._parse(source)
    assert hoisting.early_closes(source, root) is None
    assert _is_hidden(html)


def test_a_replay_that_gives_up_does_not_switch_off_reopened_elements(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    def gives_up(
        source: str,
        root: Any,
        expired: Callable[[], bool] | None = None,
        original: str | None = None,
        reopened: dict[Any, list[Any]] | None = None,
    ) -> None:
        calls.append(source)

    monkeypatch.setattr(html_module, "early_closes", gives_up)
    assert _is_hidden('<p><b style="display:none">x</p><p>{c}</p>')
    assert calls


REOPENED_HIDDEN = {
    "next_paragraph": '<p><b style="display:none">x</p><p>{c}</p>',
    "tail": '<p><b style="display:none">x</p>{c}',
    "later_block": '<p><b style="display:none">x</p><div><p>{c}</p></div>',
    "after_other_content": '<p><b style="display:none">x</p><p>one</p><p>{c}</p>',
    "div_end": '<div><p><b style="display:none">x</div>{c}',
    "list_item": '<ul><li><b style="display:none">x<li>{c}</ul>',
    "after_the_list": '<ul><li><b style="display:none">x</ul>{c}',
    "inside_formatting": '<b><i style="display:none">x</b>{c}',
    "deeper_run": '<p><b><i style="display:none">x</p>{c}',
    "paragraph_start": '<p><b style="display:none">x<p>{c}',
    "link": '<p><a href="https://example.com/" style="display:none">x</p><p>{c}</p>',
    "font": '<p><font style="display:none">x</p><p>{c}</p>',
    "em": '<p><em style="display:none">x</p><p>{c}</p>',
    "strong": '<p><strong style="display:none">x</p><p>{c}</p>',
    "sheet_rule": "<style>.h{display:none}</style><p><b class=h>x</p><p>{c}</p>",
    "tiny": '<p><b style="font-size:0">x</p><p>{c}</p>',
    "invisible": '<p><i style="visibility:hidden">x</p><p>{c}</p>',
    "opacity": '<p><b style="opacity:0">x</p><p>{c}</p>',
    "white_on_white": '<p><font color="#ffffff">x</p><p>{c}</p>',
    "colour_style": '<div style="background:#fff"><p><b style="color:#fff">x</p><p>{c}</p></div>',
    "inside_a_cell_after": (
        '<table><tr><td><p><b style="display:none">x</p><p>{c}</p></td></tr></table>'
    ),
    "past_a_closed_cell": (
        '<p><b style="display:none">x</p><table><tr><td>one</td></tr></table><p>{c}</p>'
    ),
    "block_with_a_colour_of_its_own": '<p><font color="#ffffff">x</p><p style="color:#000">{c}</p>',
    "block_with_a_size_of_its_own": (
        '<p><b style="font-size:0">x</p><p style="font-size:16px">{c}</p>'
    ),
    "block_with_visibility_of_its_own": (
        '<p><i style="visibility:hidden">x</p><div style="visibility:visible">{c}</div>'
    ),
    "inside_a_hidden_parent": '<p style="display:none"><b style="color:#fff">x</p><p>{c}</p>',
    "inside_a_hidden_div": '<div style="display:none"><p><font color="#ffffff">x</div>{c}',
    "hoisted_inside_a_hidden_parent": (
        '<div style="display:none"><b style="display:none">x<p>one</p></div>{c}'
    ),
    "hoisted_inside_a_hidden_parent_styled": (
        '<div style="display:none"><font color="#ffffff">x<center>one</center></div>{c}'
    ),
    "inside_a_collapsed_details": (
        '<details><summary>s</summary><b style="display:none">x</details>{c}'
    ),
    "after_a_script": '<p><b style="display:none">x</p><script>1</script><p>{c}</p>',
    "script_escape_then_comment_end": (
        "<script><!--<script></script><b>y</b>--></script>"
        '<p><b style="display:none">x</p><p>{c}</p><!-- a --!><b>z</b> -->'
    ),
    "empty_comment_then_tag": (
        '<!--><b>y</b>--><p><b style="display:none">x</p><p>{c}</p><!-- a --!><b>z</b> -->'
    ),
    "dash_empty_comment_then_tag": (
        '<!---><b>y</b>--><p><b style="display:none">x</p><p>{c}</p><!-- a --!><b>z</b> -->'
    ),
    "closed_in_a_hidden_span": (
        '<div><span style="display:none"><i><b style="color:#fff">x</i></span></div>{c}'
    ),
    "closed_in_a_hidden_paragraph": ('<div><p hidden><u><s style="font-size:0">x</u></p></div>{c}'),
    "closed_deeper_in_a_hidden_span": (
        '<div><span style="display:none"><i><em><b style="color:#fff">x</em></i></span></div>{c}'
    ),
    "closed_in_a_hidden_span_display": (
        '<div><span style="display:none"><i><b style="display:none">x</i></span></div>{c}'
    ),
    "closed_in_a_hidden_span_visibility": (
        '<div><span style="display:none"><i><b style="visibility:hidden">x</i></span></div>{c}'
    ),
    "second_of_two": '<p><b style="display:none">x</p><p><i style="color:#fff">y</p><p>{c}</p>',
}


@pytest.mark.parametrize("name", REOPENED_HIDDEN)
def test_a_formatting_element_closed_without_its_end_tag_covers_what_follows(
    name: str, reading: str
) -> None:
    assert _is_hidden(REOPENED_HIDDEN[name])


REOPENED_KEPT = {
    "unstyled_bold": "<p><b>x</p><p>{c}</p>",
    "unstyled_run": "<p><b><i>x</p><p>{c}</p>",
    "plain_link": '<p><a href="https://example.com/">x</p><p>{c}</p>',
    "dark_font": '<p><font color="#333333">x</p><p>{c}</p>',
    "face_only": '<p><font face="Arial" size="2">x</p><p>{c}</p>',
    "visible_style": '<p><b style="color:#333;font-weight:bold">x</p><p>{c}</p>',
    "styled_then_text_in_a_cell": (
        '<p><b style="display:none">x</p><table><tr><td>{c}</td></tr></table>'
    ),
    "styled_inside_a_cell": (
        '<table><tr><td><b style="display:none">x</td><td>{c}</td></tr></table><p>{c}</p>'
    ),
    "cell_then_text": '<table><tr><td><font color="#ffffff">x</td></tr></table><p>{c}</p>',
    "caption": (
        '<table><caption><b style="display:none">x</caption><tr><td>1</td></tr></table><p>{c}</p>'
    ),
    "list": "<ul><li><b>x<li>{c}</ul>",
}


@pytest.mark.parametrize("name", REOPENED_KEPT)
def test_a_formatting_element_that_styles_nothing_or_ends_at_a_cell_covers_nothing(
    name: str, reading: str
) -> None:
    assert _kept(REOPENED_KEPT[name])


EXPLICITLY_CLOSED = [
    '<p><b style="display:none">x</b></p><p>{c}</p>',
    '<p><b style="display:none">x</b></p>{c}',
    '<div><b style="display:none"><i>x</i></b></div><p>{c}</p>',
    '<p><b style="display:none">x</b>y</p><p>{c}</p>',
    '<ul><li><b style="display:none">x</b><li>{c}</ul>',
]


@pytest.mark.parametrize("html", EXPLICITLY_CLOSED)
def test_a_formatting_element_with_its_end_tag_is_not_opened_again(html: str, reading: str) -> None:
    assert _kept(html)


def test_the_replay_reads_a_page_whose_text_follows_an_element_with_children() -> None:
    if hoisting.etree.LIBXML_VERSION[:2] != hoisting.LIBXML2_MODELLED:
        pytest.skip("the source replay models another libxml2")
    source = "<p><b>x</b></p>y"
    root, _ = html_module._parse(source)
    assert hoisting.early_closes(source, root) == {}


def test_many_distinct_styled_runs_hide_what_follows(reading: str) -> None:
    runs = "".join(f'<p><b style="color:#00000{i}">x</p>' for i in range(10))
    assert _is_hidden(runs + "<p>{c}</p>")


def test_a_long_run_of_open_formatting_elements_hides_what_follows(reading: str) -> None:
    run = "<b>" * 20 + '<b style="color:#333">'
    assert _is_hidden(f"<p>{run}x</p><p>{{c}}</p>")


def test_reopened_elements_are_judged_in_linear_time(reading: str) -> None:
    def work(n: int) -> object:
        return html_to_text('<p><b style="color:#333">x</p>' * n + "<p>y</p>" * n)

    assert_scales_linearly(work, 1000, 4000)


def test_the_most_runs_that_are_followed_cost_a_few_times_a_page_without_them(
    reading: str,
) -> None:
    runs = "".join(f'<p><b style="color:#33333{i}">x</p>' for i in range(4))
    plain = "<p>y</p>" * 20000
    assert_costs_at_most(lambda: html_to_text(runs + plain), lambda: html_to_text(plain), 12.0)


HOISTED_THEN_PARENT_END = [
    '<div><b style="display:none">x<p>one</p></div>{c}',
    '<div><b style="display:none">x<p>one</p></div><p>{c}</p>',
    '<div><font style="font-size:0">x<center>one</center></div>{c}',
    '<div><a href="https://example.com/" style="display:none"><table><tr><td>x</td></tr></table>'
    "</div>{c}",
    '<div><b style="display:none">x<p>one</p><i>two</i></div>{c}',
]


@pytest.mark.parametrize("html", HOISTED_THEN_PARENT_END)
def test_a_hoisted_formatting_element_is_opened_again_where_its_parent_ends(
    html: str, reading: str
) -> None:
    assert _is_hidden(html)


HOISTED_AND_CLOSED = [
    '<div><b style="display:none">x<p>one</p></b></div>{c}',
    '<div><a href="https://example.com/" style="display:none"><table><tr><td>x</td></tr></table>'
    "</a></div>{c}",
    "<div><b>x<p>one</p></div>{c}",
    '<table><tr><td><b style="display:none">x<p>one</p></td></tr></table>{c}',
]


@pytest.mark.parametrize("html", HOISTED_AND_CLOSED)
def test_a_hoisted_formatting_element_with_its_end_tag_or_in_a_cell_is_not_opened_again(
    html: str, reading: str
) -> None:
    assert _kept(html)


@settings(max_examples=200, deadline=None)
@given(
    st.lists(
        st.sampled_from(["<", "b", "/", ">", " ", "=", '"', "x", "svg", "p", "<b ", "<svg>"]),
        max_size=30,
    )
)
def test_dropping_the_slash_twice_changes_nothing_more(parts: list[str]) -> None:
    once = html_module._html5_tags("".join(parts))
    assert html_module._html5_tags(once) == once


def test_the_replay_of_many_hoisted_formatting_elements_is_linear() -> None:
    if not _modelled():
        pytest.skip("the source replay models another libxml2")

    def work(n: int) -> object:
        source = "<div>" + '<b style="color:#333">x<p>y</p>' * n + "</b>" * n
        root, _ = html_module._parse(source)
        return hoisting.early_closes(source, root, None, None, {})

    assert_scales_linearly(work, 2000, 8000)
    source = "<div>" + '<b style="color:#333">x<p>y</p>' * 50 + "</b>" * 50
    root, _ = html_module._parse(source)
    assert hoisting.early_closes(source, root, None, None, {}) is not None


def test_a_page_of_many_hoisted_formatting_elements_is_read_in_linear_time() -> None:
    def work(n: int) -> object:
        return html_to_text("<div>" + '<b style="color:#333">x<p>y</p>' * n + "</b>" * n)

    assert_scales_linearly(work, 2000, 8000)


def _worst_case_reopened(siblings: int) -> str:
    """Four runs of as many styled formatting elements as are followed, then elements that each
    have a style of their own, so that no judgement of the reopened elements can be reused."""
    runs = "".join(
        "<p>" + "".join(f'<b style="color:#{16 + i * 4 + r:02x}2020">' for i in range(15)) + "x</p>"
        for r in range(4)
    )
    rest = "".join(
        f'<div style="color:#{k % 256:02x}{k // 256:02x}33">y</div>' for k in range(siblings)
    )
    return runs + rest + "<p>{c}</p>"


def test_each_element_judged_inside_many_reopened_elements_costs_a_bounded_multiple(
    reading: str,
) -> None:
    worst = _worst_case_reopened(6000)
    plain = worst.replace(worst[: worst.index("<div")], "")
    assert_costs_at_most(lambda: html_to_text(worst), lambda: html_to_text(plain), 4.0)
    assert _is_hidden(worst)


BUTTON = '<a href="https://example.com/" style="color:#fff">Open</a>'


def test_a_name_whose_tree_does_not_pair_with_the_source_closes_none() -> None:
    def closed(source: str, tree: str) -> int:
        root = hoisting.etree.fromstring(tree.encode(), hoisting.etree.HTMLParser())
        return len(hoisting.closed_elements(source, root))

    assert closed(BUTTON, f"<html><body>{BUTTON}</body></html>") == 1
    # A libxml2 that reads "<a<b>" as an "a" has one more of them than the source has start tags.
    assert closed("<a<b>x</a<b>" + BUTTON, f"<html><body><a>x</a>{BUTTON}</body></html>") == 0


def test_a_tree_that_shifts_the_pairing_of_equal_counts_closes_none() -> None:
    source = f"<b>y</b>{BUTTON}"
    root = hoisting.etree.fromstring(
        f"<html><body>{BUTTON}<b>y</b></body></html>".encode(), hoisting.etree.HTMLParser()
    )
    assert len(hoisting.closed_elements(source, root)) == 0


def test_a_tree_that_does_not_pair_with_the_source_hides_what_follows_a_styled_link(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    html = '<a<b>x</a<b><div style="background:#222"><p>' + BUTTON + "</p></div><p>{c}</p>"
    real = html_module._parse
    parsed: list[str] = []

    def reads_an_a(source: str) -> tuple[object, bool]:
        parsed.append(source)
        return real(source.replace("<a<b>", "<a>").replace("</a<b>", "</a>"))

    monkeypatch.setattr(hoisting, "LIBXML2_MODELLED", (0, 0))
    monkeypatch.setattr(html_module, "_parse", reads_an_a)
    assert _is_hidden(html)
    assert parsed


# --- colour schemes, fades and filters (#310, #311) ----------------------------------------

UNREADABLE_SCHEMES = ["var(--s)", "light foo", "dark-ish", "light dark var(--s)"]


@pytest.mark.parametrize("value", UNREADABLE_SCHEMES)
def test_an_unreadable_colour_scheme_is_judged_on_both_canvases(value: str) -> None:
    assert _is_hidden(f'<div style="color-scheme:{value};background:#fff">{{c}}</div>')
    assert _is_hidden(
        f'<meta name="color-scheme" content="{value}"><div style="background:#fff">{{c}}</div>'
    )
    assert _kept(f'<div style="color-scheme:{value};background:#fff;color:#000">{{c}}</div>')


def test_an_element_that_keeps_light_on_a_dark_canvas_is_judged_there() -> None:
    meta = '<meta name="color-scheme" content="light dark">'
    assert _is_hidden(meta + '<div style="color-scheme:light"><p>{c}</p></div>')
    assert _kept(meta + "<div><p>{c}</p></div>")
    assert _kept('<div style="color-scheme:light"><p>{c}</p></div>')


@pytest.mark.parametrize(
    ("root", "sure"),
    [
        (
            '<html style="color-scheme:light dark;color-scheme:light"><body>',
            '<html style="color-scheme:light dark"><body>',
        ),
        (
            '<style>:root{color-scheme:light dark}</style><html style="color-scheme:light"><body>',
            "<style>:root{color-scheme:light dark}</style>",
        ),
        (
            '<meta name="color-scheme" content="light dark">'
            '<meta name="color-scheme" content="light">',
            '<meta name="color-scheme" content="light dark">' * 2,
        ),
    ],
)
def test_a_root_that_may_keep_light_is_not_read_as_surely_dark(root: str, sure: str) -> None:
    assert _is_hidden(root + "<p>{c}</p>")
    assert _kept(sure + "<p>{c}</p>")


@pytest.mark.parametrize(
    ("parent", "hidden"),
    [("opacity:.2", True), ("filter:opacity(.2)", True), ("opacity:.6", False)],
)
def test_inherit_applies_the_parents_fade_again(parent: str, hidden: bool) -> None:
    name = parent.split(":")[0]
    html = f'<div style="{parent}"><p style="{name}:inherit">{{c}}</p></div>'
    assert _is_hidden(html) is hidden
    assert _kept(html.replace(f"{name}:inherit", f"{name}:initial"))


@pytest.mark.parametrize(
    ("declared", "hidden"),
    [
        ("filter:var(--f, opacity(.05))", True),
        ("filter:var(--f, blur(1px))", False),
        ("--f:opacity(5%);filter:var(--f)", True),
        ("mix-blend-mode:var(--m, screen)", True),
        ("mix-blend-mode:var(--m, normal)", False),
        ("opacity:var(--o, .05)", True),
        ("--o:.6;opacity:var(--o)", False),
    ],
)
def test_a_variable_resolves_into_the_fade_and_filter_rules(declared: str, hidden: bool) -> None:
    assert _is_hidden(f'<span style="{declared}">{{c}}</span>') is hidden
