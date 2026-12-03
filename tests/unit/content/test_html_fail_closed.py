"""Known fail-opens in the hidden-content classes the reader already has (T-04, #14)."""

from __future__ import annotations

import pytest

from mailferret.content.css import (
    _VARIABLE_PROPERTIES,
    UNKNOWN,
    Scope,
    evaluate,
    parse_declarations,
)
from mailferret.content.html import NOTE_HIDDEN, html_to_text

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
    "initial_is_transparent": (
        f'<div style="background:{TRANSLUCENT}">'
        '<span style="background:initial;color:#3f3f3f">{c}</span></div>'
    ),
}


@pytest.mark.parametrize("name", INHERIT_KEPT)
def test_background_inherit_over_an_opaque_or_absent_layer_is_unchanged(name: str) -> None:
    assert _kept(INHERIT_KEPT[name])
