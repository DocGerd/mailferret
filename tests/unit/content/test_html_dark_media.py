"""Text hidden only under ``@media (prefers-color-scheme: ...)`` is judged in that reading (T-04).

Rules in a recognised block form a second reading of the style sheet; a form not recognised that
names the feature may apply in either. Text hidden in any reading is hidden.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest

from mailferret.content import css as css_module
from mailferret.content import hoisting
from mailferret.content import html as html_module
from mailferret.content.css import (
    Expired,
    Sheet,
    Style,
    media_attribute,
    parse_media_stylesheet,
    parse_stylesheet,
)
from mailferret.content.html import (
    NOTE_HIDDEN,
    NOTE_LIMIT_DEADLINE,
    NOTE_PARSE_FAILED,
    html_to_text,
    mark_cleaned_in_styles,
)
from mailferret.limits import MAX_SIZED_CONDITIONS
from tests.unit.content.timing import assert_costs_at_most, assert_scales_linearly

CANARY = "CANARY-TEXT"
DARK = "@media (prefers-color-scheme: dark)"
LIGHT = "@media (prefers-color-scheme: light)"


def _shown(html: str) -> bool:
    return CANARY in html_to_text(html.replace("{c}", CANARY)).text


def _hidden(html: str) -> bool:
    result = html_to_text(html.replace("{c}", CANARY))
    return CANARY not in result.text and NOTE_HIDDEN in result.notes


def _page(css: str, body: str = '<p class="a">{c}</p>') -> str:
    return f"<style>{css}</style>{body}"


def _in(prelude: str, rules: str) -> str:
    return _page(f"{prelude}{{{rules}}}")


# --- hidden in the dark reading ---------------------------------------------------------------

HIDDEN_IN_DARK = {
    "white_on_white": _in(DARK, ".a{color:#fff;background:#fff}"),
    "white_on_default_canvas": _in(DARK, ".a{color:#fff}"),
    "low_contrast": _in(DARK, ".a{color:#888;background:#898989}"),
    "tag_rule": _in(DARK, "p{color:#fff}"),
    "id_rule": _page(f"{DARK}{{#i{{color:#fff}}}}", '<p id="i">{c}</p>'),
    "tag_class_rule": _in(DARK, "p.a{color:#fff}"),
    "selector_list": _in(DARK, ".b,.a{color:#fff}"),
    "display_none": _in(DARK, ".a{display:none}"),
    "font_size_zero": _in(DARK, ".a{font-size:0}"),
    "opacity_zero": _in(DARK, ".a{opacity:0}"),
    "visibility_hidden": _in(DARK, ".a{visibility:hidden}"),
    "background_turns_light": _page(
        f".a{{color:#fff;background:#000}}{DARK}{{.a{{background:#fff}}}}"
    ),
    "text_turns_to_the_background": _page(
        f"body{{background:#111}}{DARK}{{.a{{color:#111}}}}",
        '<body><p class="a">{c}</p></body>',
    ),
    "screen_type": _in("@media screen and (prefers-color-scheme: dark)", ".a{color:#fff}"),
    "all_type": _in("@media all and (prefers-color-scheme: dark)", ".a{color:#fff}"),
    "case_and_space": _in("@MEDIA(  PREFERS-COLOR-SCHEME :DARK  )", ".a{color:#fff}"),
    "escaped_feature": _in("@media (prefers-color-sche\\6d e: dark)", ".a{color:#fff}"),
    "important_beats_id": _page(
        f"{DARK}{{.a{{color:#fff!important}}}}#i{{color:#000}}",
        '<p id="i" class="a">{c}</p>',
    ),
    "later_dark_rule_wins": _page(f".a{{color:#000}}{DARK}{{.a{{color:#fff}}}}"),
    "id_in_block_beats_class_after": _page(
        f"{DARK}{{#i{{color:#fff}}}}.a{{color:#000}}", '<p id="i" class="a">{c}</p>'
    ),
    "second_style_element": f"<style>{DARK}{{.a{{color:#fff}}}}</style><style>.b{{}}</style>"
    '<p class="a">{c}</p>',
    "inherited": _page(f"{DARK}{{.a{{color:#fff}}}}", '<div class="a"><p><b>{c}</b></p></div>'),
}


@pytest.mark.parametrize("name", sorted(HIDDEN_IN_DARK))
def test_text_hidden_only_in_the_dark_reading_is_hidden(name: str) -> None:
    assert _hidden(HIDDEN_IN_DARK[name])


# --- hidden in the light reading ---------------------------------------------------------------

HIDDEN_IN_LIGHT = {
    "light": _in(LIGHT, ".a{color:#fff;background:#fff}"),
    "light_screen": _in("@media screen and (prefers-color-scheme: light)", ".a{color:#fff}"),
}


@pytest.mark.parametrize("name", sorted(HIDDEN_IN_LIGHT))
def test_text_hidden_only_in_the_light_reading_is_hidden(name: str) -> None:
    assert _hidden(HIDDEN_IN_LIGHT[name])


def test_a_light_block_does_not_apply_in_the_dark_reading() -> None:
    sheet = parse_stylesheet(f"{LIGHT}{{.a{{color:#fff}}}}")
    assert set(sheet.views) == {"light"}
    assert _shown(_page(f"{LIGHT}{{.a{{color:#fff}}}}", '<p class="a" style="color:#000">{c}</p>'))


def test_a_dark_block_does_not_apply_in_the_light_reading() -> None:
    sheet = parse_stylesheet(f"{DARK}{{.a{{color:#fff}}}}")
    assert set(sheet.views) == {"dark"}


# --- ordinary mail stays visible --------------------------------------------------------------

ORDINARY = {
    "newsletter": _page(
        f"body{{background:#fff;color:#222}}a{{color:#0b57d0}}"
        f"{DARK}{{body{{background:#111;color:#eee}}a{{color:#8ab4f8}}.card{{background:#222}}}}",
        '<body><div class="card"><p>{c}</p><a href="https://example.com/x">link</a></div></body>',
    ),
    "light_text_on_dark_card": _page(
        f"{DARK}{{.card{{background:#222}}.t{{color:#eee}}}}",
        '<div class="card"><p class="t">{c}</p></div>',
    ),
    "light_text_dark_body": _page(
        f"{DARK}{{body{{background:#000;color:#fff}}}}", "<body><p>{c}</p></body>"
    ),
    "dark_text_stays_dark": _page(
        f".a{{color:#222}}{DARK}{{.a{{color:#222}}}}", '<p class="a">{c}</p>'
    ),
    "link_colour_only": _page(
        f"{DARK}{{a{{color:#8ab4f8}}}}", '<p><a href="https://example.com/x">{c}</a></p>'
    ),
    "image_only": _page(f"{DARK}{{img{{opacity:.9}}}}", '<p><img alt="x" src="">{c}</p>'),
    "light_override_kept_dark": _page(
        f".a{{color:#fff}}{DARK}{{.a{{color:#222}}}}", '<p class="a" style="color:#222">{c}</p>'
    ),
    "meta_scheme_with_block": '<meta name="color-scheme" content="light dark">'
    + _page(
        f".card{{background:#fff;color:#1f1f1f}}"
        f"{DARK}{{.card{{background:#1e1e1e!important;color:#e3e3e3!important}}}}",
        '<div class="card"><p>{c}</p></div>',
    ),
    "print_block": _in("@media print", ".a{display:none}"),
    "width_block": _in("@media (max-width:480px)", ".a{display:none}"),
    "responsive_block": _in("@media only screen and (max-width:600px)", ".a{font-size:12px}"),
    "other_feature": _in("@media (min-resolution:2dppx)", ".a{color:#fff}"),
    "unrelated_at_rule": _page("@font-face{font-family:x}@page{margin:1cm}"),
    "dark_block_without_rules": _in(DARK, "@font-face{font-family:x}"),
    "dark_font_rule_text_sizes": _in(DARK, ".a{font-size:16px;color:#000}"),
}


@pytest.mark.parametrize("name", sorted(ORDINARY))
def test_ordinary_dark_mode_markup_is_kept(name: str) -> None:
    assert _shown(ORDINARY[name])


# --- unrecognised conditions fail closed -------------------------------------------------------

UNRECOGNISED = [
    "not (prefers-color-scheme: light)",
    "not all and (prefers-color-scheme: light)",
    "not (prefers-color-scheme: dark)",
    "(prefers-color-scheme: dark), print",
    "print, (prefers-color-scheme: dark)",
    "(prefers-color-scheme: dark) or (min-width:0)",
    "(prefers-color-scheme)",
    "(prefers-color-scheme: other)",
    "prefers-color-scheme: dark",
    "(prefers-color-scheme: dark) and",
    "(prefers-color-scheme:dark)(min-width:0)",
    "(prefers-color-scheme = dark)",
    "(prefers-color-scheme: dark) and (prefers-color-scheme: light)",
    "((prefers-color-scheme: dark))",
    "(width > 0) and (prefers-color-scheme: dark)",
    "print and (prefers-color-scheme: dark)",
    "(prefers-color-scheme: dark) and (min-width:0) and (max-width:9px)",
    "(prefers-color-scheme: dark) and (color)",
    "(prefers-color-scheme: dark) and (min-width:calc(1px))",
    "(prefers-color-scheme: dark) and (min-width:1vw)",
    "(prefers-color-scheme: dark) and (orientation: portrait)",
    "(prefers-color-scheme: dark) and (min-width:40em)",
    "(prefers-color-scheme: dark) and (max-width:25rem)",
    "(prefers-color-scheme: dark) and (min-height:1.5em)",
    "(prefers-color-scheme: dark) and (max-width:600)",
    "(prefers-color-scheme: dark) and (min-width:0em)",
    "(prefers-color-scheme: dark) and (min-width:0.0)",
    "(prefers-color-scheme: dark) and (min-width:20ch)",
    "(prefers-color-scheme: dark) and (min-width:50vh)",
    "(prefers-color-scheme: dark) and (min-width:5cm)",
    "(prefers-color-scheme: dark) and (min-width:1in)",
    "(max-width:600) and (prefers-color-scheme: light)",
    "(prefers-color-scheme: dark) and (min-width:1PX1)",
    "(prefers-color-scheme: dar\u212a)",
    "(prefers-color-scheme:\u00a0dark)",
    "(prefers-color-scheme:\u2003dark)",
    "(prefers-color-scheme:\u3000dark)",
    "\\28 prefers-color-scheme: dark)",
    "(prefers-color-scheme\\3a dark)",
    "(prefers-color-scheme: dark) and (min-width: \\30 px)",
    "(prefers-color-scheme: dark)\u00a0and (min-width: 0px)",
    "(prefers-color-scheme: dark) and\u00a0(min-width: 0px)",
    "(prefers-color-scheme: dark) and (min-width: \u0660px)",
    "(prefers-color-scheme: dark) and (max-width: \u0666\u0660\u0660px)",
    "(prefers-color-scheme: dark) and (max-width: \uff16\uff10\uff10px)",
    "(prefers-color-scheme: dark)and (min-width: 0px)",
    "(prefers-color-scheme: dark) and(min-width: 0px)",
    "not (prefers-color-scheme: dark) and (min-width:0)",
    "(min-width:0) or (prefers-color-scheme: dark)",
    "(prefers-color-scheme: dark) and not (min-width:0)",
    "only (prefers-color-scheme: dark)",
    "only print and (prefers-color-scheme: dark)",
    "screen only and (prefers-color-scheme: dark)",
    "(prefers-color-sche\\6d e: dark) and (min-width:0) and (x)",
]


@pytest.mark.parametrize("condition", UNRECOGNISED)
def test_an_unrecognised_condition_naming_the_feature_hides_what_its_rules_match(
    condition: str,
) -> None:
    css = f"@media {condition}{{.a{{color:#222}}}}"
    assert set(parse_stylesheet(css).views) == {"dark"}
    assert _hidden(_page(css))


@pytest.mark.parametrize("condition", UNRECOGNISED)
def test_a_rule_of_an_unrecognised_condition_is_not_a_cascade_that_can_show_text(
    condition: str,
) -> None:
    hide = f"{DARK}{{.a{{color:#fff}}}}"
    later = f"@media {condition}{{.a{{color:#000!important}}}}"
    assert _hidden(_page(hide + later))
    assert _hidden(_page(later + hide))
    assert _hidden(_page(f".a{{color:#fff}}{later}"))


NESTED = {
    "supports": "@supports (display:block){%s{.a{color:#222}}}",
    "layer": "@layer x{%s{.a{color:#222}}}",
    "container": "@container (min-width:0){%s{.a{color:#222}}}",
    "media_in_media": "@media (min-width:0){%s{.a{color:#222}}}",
    "dark_in_dark": f"{DARK}{{%s{{.a{{color:#222}}}}}}",
    "light_in_dark": f"{LIGHT}{{%s{{.a{{color:#222}}}}}}",
    "escaped_in_supports": "@supports (display:block){@media (prefers-color-sche\\6d e: dark)"
    "{.a{color:#222}}}",
}


@pytest.mark.parametrize("name", sorted(NESTED))
def test_a_nested_rule_naming_the_feature_hides_what_it_matches(name: str) -> None:
    css = NESTED[name] % DARK if "%s" in NESTED[name] else NESTED[name]
    assert _hidden(_page(css))
    undo = f"{DARK}{{.a{{color:#fff}}}}@supports (x:y){{{DARK}{{.a{{color:#000!important}}}}}}"
    assert _hidden(_page(undo))


def test_a_rule_in_a_block_nested_in_a_dark_block_hides_but_its_siblings_are_read() -> None:
    css = f"{DARK}{{.ok{{color:#222}}@media (min-width:0){{.a{{color:#222}}}}}}"
    assert _hidden(_page(css))
    assert _shown(_page(css, '<p class="ok">{c}</p>'))


def test_a_block_nested_in_a_style_rule_that_names_the_feature_hides_the_rule() -> None:
    assert _hidden(_page(f".a{{{DARK}{{color:#fff}}}}"))
    assert _hidden(_page(f".a{{color:#fff;{DARK}{{color:#000}}}}"))
    assert _shown(_page(".a{.b{color:#fff}}"))


def test_no_preference_is_not_a_light_reading() -> None:
    css = "@media (prefers-color-scheme: no-preference){.a{color:#222}}"
    assert "light" not in parse_stylesheet(css).views
    assert _hidden(_page(css))


def test_a_condition_that_names_no_colour_scheme_is_not_read_as_before() -> None:
    sheet = parse_stylesheet("@media (min-width:0){.a{color:#fff}}@media print{.a{color:#fff}}")
    assert sheet.views == {}


def test_a_rule_that_is_not_a_lone_selector_is_not_read_in_a_block() -> None:
    css = f"{DARK}{{div .a{{color:#fff}}}}"
    assert _shown(_page(css, '<div><p class="a">{c}</p></div>'))


def test_a_style_rule_nested_in_a_block_rule_is_not_read_as_a_top_level_one() -> None:
    css = f"{DARK}{{.b{{.a{{color:#fff}}}}}}"
    assert _shown(_page(css))


# --- the cascade of a reading ------------------------------------------------------------------


def test_a_later_top_level_rule_beats_an_earlier_dark_one_in_the_dark_reading() -> None:
    assert _shown(_page(f"{DARK}{{.a{{color:#fff}}}}.a{{color:#000}}"))


def test_a_dark_rule_can_not_hide_what_a_later_important_top_level_rule_shows() -> None:
    assert _shown(_page(f"{DARK}{{.a{{color:#fff}}}}.a{{color:#000!important}}"))


def test_the_second_style_element_orders_after_the_first_for_a_dark_rule() -> None:
    html = f"<style>{DARK}{{.a{{color:#fff}}}}</style><style>.a{{color:#000}}</style>"
    assert _shown(html + '<p class="a">{c}</p>')
    html = f"<style>.a{{color:#000}}</style><style>{DARK}{{.a{{color:#fff}}}}</style>"
    assert _hidden(html + '<p class="a">{c}</p>')


def test_a_text_hidden_in_the_base_stays_hidden_whatever_a_block_says() -> None:
    assert _hidden(_page(f".a{{color:#fff}}{DARK}{{.a{{color:#000}}}}"))
    assert _hidden(_page(f".a{{color:#fff}}{LIGHT}{{.a{{color:#000}}}}"))
    assert _hidden(_page(f".a{{display:none}}{DARK}{{.a{{display:block}}}}"))


def test_update_orders_a_later_sheet_after_the_dark_rules_of_an_earlier_one() -> None:
    first = parse_stylesheet(f"{DARK}{{.v{{color:#111}}}}")
    first.update(parse_stylesheet(".v{color:#222}"))
    color = first.views["dark"].style_for("p", ["v"], None).normal.color
    assert color == (0x22, 0x22, 0x22)
    reverse = parse_stylesheet(".v{color:#222}")
    reverse.update(parse_stylesheet(f"{DARK}{{.v{{color:#111}}}}"))
    color = reverse.views["dark"].style_for("p", ["v"], None).normal.color
    assert color == (0x11, 0x11, 0x11)
    assert reverse.style_for("p", ["v"], None).normal.color == (0x22, 0x22, 0x22)


def test_the_base_sheet_never_holds_a_blocks_rules() -> None:
    sheet = parse_stylesheet(f"{DARK}{{.v{{color:#111}}}}{LIGHT}{{.w{{color:#111}}}}")
    assert sheet.style_for("p", ["v"], None).normal.color is None
    assert sheet.style_for("p", ["w"], None).normal.color is None


def test_a_top_level_rule_after_a_block_is_in_every_reading() -> None:
    sheet: Sheet = parse_stylesheet(f"{DARK}{{.v{{color:#111}}}}.w{{color:#222}}")
    assert sheet.views["dark"].style_for("p", ["w"], None).normal.color == (0x22, 0x22, 0x22)
    assert sheet.style_for("p", ["w"], None).normal.color == (0x22, 0x22, 0x22)


# --- color-scheme -----------------------------------------------------------------------------


def test_a_dark_block_that_turns_the_background_dark_hides_black_text() -> None:
    meta = '<meta name="color-scheme" content="light dark">'
    css = f"{DARK}{{body{{background:#111}}}}"
    assert _hidden(meta + _page(css, '<body><p style="color:#000">{c}</p></body>'))


def test_a_color_scheme_in_a_dark_block_still_makes_the_document_dark() -> None:
    css = f"{DARK}{{:root{{color-scheme:dark}}}}"
    assert _hidden(_page(css, '<p style="color:#000;background:#000">{c}</p>'))
    sheet = parse_stylesheet(css)
    assert sheet.admits_dark
    assert sheet.views["dark"].admits_dark


def test_a_color_scheme_does_not_make_a_dark_block_win_over_the_light_canvas() -> None:
    meta = '<meta name="color-scheme" content="light dark">'
    css = f".a{{color:#fff}}{DARK}{{body{{background:#000}}}}"
    assert _hidden(meta + _page(css))


def test_the_dark_reading_is_judged_on_the_light_canvas_without_a_scheme() -> None:
    assert _hidden(_in(DARK, ".a{color:#fefefe}"))
    assert _shown(_in(DARK, ".a{color:#d0d0d0}"))


# --- bounded cost -----------------------------------------------------------------------------


def _many(rules: int) -> str:
    css = "".join(f".c{i}{{color:#eee}}" for i in range(rules))
    body = "".join(f'<p class="c{i}">x</p>' for i in range(rules))
    return f"<style>{DARK}{{{css}}}</style>{body}"


def test_a_dark_block_costs_linear_time_in_its_rules_and_elements() -> None:
    assert "x" in html_to_text(_many(50)).text
    assert_scales_linearly(lambda n: html_to_text(_many(n)), 500, 2000)


def test_a_dark_block_costs_a_bounded_multiple_of_the_same_page_without_it() -> None:
    rules = 1500
    css = "".join(f".c{i}{{color:#eee}}" for i in range(rules))
    body = "".join(f'<p class="c{i}">x</p>' for i in range(rules))
    plain = f"<style>{css}</style>{body}"
    dark = f"<style>{DARK}{{{css}}}</style>{body}"
    assert "dark" in parse_stylesheet(f"{DARK}{{{css}}}").views
    assert_costs_at_most(lambda: html_to_text(dark), lambda: html_to_text(plain), 6.0)


def test_deeply_nested_blocks_in_a_dark_block_cost_linear_time() -> None:
    def page(depth: int) -> str:
        inner = "@media (min-width:0){" * depth + ".a{color:#fff}" + "}" * depth
        return _page(f"{DARK}{{{inner}}}")

    assert _hidden(page(200))
    assert_scales_linearly(lambda n: html_to_text(page(n)), 1000, 4000)


def test_many_leaves_under_deep_at_rules_cost_linear_time() -> None:
    def page(count: int) -> str:
        inner = "@x{" * count + "b{color:#fff}" * count + "}" * count
        return _page(f"{DARK}{{{inner}}}")

    assert_scales_linearly(lambda n: html_to_text(page(n)), 1000, 4000)
    assert_scales_linearly(
        lambda n: parse_stylesheet(f"{DARK}{{" + "@x{" * n + "b{c:d}" * n + "}}"), 1000, 4000
    )


def test_the_block_scan_asks_for_the_deadline() -> None:
    body = "@x{b{color:#fff}}" * 5000
    calls: list[int] = []

    def expired() -> bool:
        calls.append(1)
        return len(calls) > 3

    with pytest.raises(Expired):
        css_module._blocks(body, expired)
    assert len(calls) > 3
    with pytest.raises(Expired):
        parse_stylesheet(f"{DARK}{{{body}}}", expired=expired)


def test_an_unclosed_block_and_stray_braces_never_raise() -> None:
    for css in (f"{DARK}{{.a{{color:#fff}}", f"{DARK}}}}}{{{{{{", f"{DARK}{{{{{{{{"):
        assert html_to_text(_page(css).replace("{c}", "x")).text is not None


# --- a style rule that holds a block ----------------------------------------------------------

HOLDS_A_BLOCK = {
    "dark_in_dark": f"{DARK}{{.a{{{DARK}{{color:#fff}}}}}}",
    "width_in_dark": f"{DARK}{{.a{{@media (min-width:0){{color:#fff}}}}}}",
    "dark_in_width": f"@media (min-width:0){{.a{{{DARK}{{color:#fff}}}}}}",
    "dark_in_supports": f"@supports (display:block){{.a{{{DARK}{{color:#fff}}}}}}",
    "own_declarations_in_untrusted": f"{DARK} and (min-width:1px){{.a{{display:none;&{{}}}}}}",
    "own_declarations_in_dark": f"{DARK}{{.a{{display:none;&{{}}}}}}",
    "child_declarations_in_dark": f"{DARK}{{.a{{&{{display:none}}}}}}",
}


@pytest.mark.parametrize("name", sorted(HOLDS_A_BLOCK))
def test_a_style_rule_holding_a_block_in_a_scheme_block_hides_what_it_matches(name: str) -> None:
    assert _hidden(_page(HOLDS_A_BLOCK[name]))


def test_a_style_rule_holding_a_block_outside_a_scheme_block_is_not_read() -> None:
    assert _shown(_page(".a{&{display:none}}"))
    assert _shown(_page("@media (min-width:0){.a{&{display:none}}}"))


# --- a style element with a media attribute ----------------------------------------------------


def _sheets(first: str, second: str, media: str, body: str = '<p class="x">{c}</p>') -> str:
    return f'<style>{first}</style><style media="{media}">{second}</style>{body}'


def test_a_style_element_for_a_colour_scheme_does_not_join_the_base_cascade() -> None:
    page = _sheets(".x{color:#fff}", ".x{color:#000}", "(prefers-color-scheme: light)")
    assert _hidden(page)
    assert _hidden(_sheets(".x{color:#fff}", ".x{color:#000}", "(prefers-color-scheme: dark)"))


def test_a_style_element_for_a_scheme_in_an_unrecognised_form_hides_what_it_matches() -> None:
    condition = "(prefers-color-scheme: dark) and (color)"
    assert _hidden(_sheets(".y{color:#222}", ".x{color:#222}", condition))
    assert _hidden(_sheets("", ".x{color:#222}", "not (prefers-color-scheme: dark)"))


def test_a_style_element_for_a_scheme_is_read_as_a_reading() -> None:
    assert _hidden(_sheets("", ".x{color:#fff}", "(prefers-color-scheme: dark)"))
    dark = _sheets("", "body{background:#111;color:#eee}", "(prefers-color-scheme: dark)")
    assert _shown(dark + "<body><p>{c}</p></body>")


def test_a_style_element_for_another_medium_is_read_as_before() -> None:
    assert _hidden(_sheets("", ".x{display:none}", "print"))
    assert _shown(_sheets(".x{color:#fff}", ".x{color:#000}", "print"))


# --- a formatting element styled only in a reading --------------------------------------------

REOPENED = {
    "closed_by_a_paragraph": "<p><b class=x>a<p>{c}</p></b></p>",
    "closed_by_a_division": "<div><b class=x>a</div>{c}",
    "ended_by_a_paragraph": "<p><b class=x>a</p><p>{c}</p><p>keep</p>",
    "ended_by_a_later_one": "<p>t<b class=x>a<p>{c}</p></b><p>keep</p>",
}


# Only the source replay (one libxml2) reads these two; elsewhere the dark reading keeps what the
# light one keeps (the tree-only fallback), so they are checked where it runs.
_REPLAYED = {"closed_by_a_paragraph", "ended_by_a_later_one"}
replay = pytest.mark.skipif(
    hoisting.etree.LIBXML_VERSION[:2] != hoisting.LIBXML2_MODELLED,
    reason="the source replay models one libxml2; elsewhere the tree-only reading applies",
)


@pytest.mark.parametrize(
    "name",
    [pytest.param(n, marks=replay) if n in _REPLAYED else n for n in sorted(REOPENED)],
)
def test_what_follows_an_element_styled_only_in_a_reading_is_hidden(name: str) -> None:
    assert _hidden(_page(f"{DARK}{{.x{{color:#fff}}}}", REOPENED[name]))


# --- characters that can not be read in a reading ---------------------------------------------


def test_text_garbled_only_in_a_reading_is_hidden() -> None:
    css = f"{DARK}{{.x{{letter-spacing:-1em}}}}"
    assert _hidden(_page(css, '<p class="x">{c}</p><p>keep</p>'))
    assert _hidden(_page(css, '<p class="x"><a href="https://example.com">l</a>{c}</p>'))


# --- the media attribute is never spliced into the sheet ---------------------------------------

_BASE_HIDES = ".x{color:#fff}"
_UNHIDES = ".x{color:#000!important}"


def _with_media(media: str, text: str = _UNHIDES) -> str:
    quoted = media.replace("&", "&amp;").replace('"', "&quot;")
    return f'<style>{_BASE_HIDES}</style><style media="{quoted}">{text}</style><p class=x>{{c}}</p>'


MEDIA_VECTORS = {
    "unterminated_comment": ("(prefers-color-scheme: dark) /*", _BASE_HIDES),
    "closing_brace": ("(prefers-color-scheme: dark)}.x{color:#000!important}@media x{", ".y{}"),
    "light_brace": ("(prefers-color-scheme:light)} .x{color:#000}", ""),
    "escaped_brace": ("(prefers-color-scheme:light)\\7d .x\\7b color:#000\\7d", ""),
    "opening_brace": ("(prefers-color-scheme: dark){.x{color:#000!important}", ""),
    "semicolon": ("(prefers-color-scheme: dark);.x{color:#000!important}", ""),
    "escaped_name": ("(prefers-color-sche\\6d e: dark) and (x)", _UNHIDES),
    "and": ("(prefers-color-scheme: dark) and (color)", _UNHIDES),
}


@pytest.mark.parametrize("name", sorted(MEDIA_VECTORS))
def test_a_media_attribute_naming_the_feature_can_not_write_into_the_base(name: str) -> None:
    media, text = MEDIA_VECTORS[name]
    assert _hidden(_with_media(media, text))


@pytest.mark.parametrize("char", list("{};/\\'\"()*@,!:<>&#%"))
def test_no_character_in_a_media_attribute_lets_a_rule_undo_the_base(char: str) -> None:
    for media in (
        f"(prefers-color-scheme: dark){char}",
        f"{char}(prefers-color-scheme: light)",
        f"(prefers-color-scheme: dark) {char} .x{{color:#000!important}}",
        f"(prefers-color-scheme:{char}dark)",
    ):
        assert _hidden(_with_media(media))


@pytest.mark.parametrize("char", list("{};/\\'\"*@"))
def test_no_character_in_the_text_of_a_scheme_sheet_lets_a_rule_undo_the_base(char: str) -> None:
    for media in ("(prefers-color-scheme: dark)", "(prefers-color-scheme: light)"):
        assert _hidden(_with_media(media, f"{char}{_UNHIDES}{char}"))
        assert _hidden(_with_media(media, f"}}{_UNHIDES}@media x{{"))


MEDIA_FORMS = {
    "(prefers-color-scheme: dark)": "@media (prefers-color-scheme: dark)",
    "  (PREFERS-COLOR-SCHEME:Light) ": "@media (prefers-color-scheme: light)",
    "screen and (prefers-color-scheme: dark)": "@media (prefers-color-scheme: dark)",
    "all and (prefers-color-scheme: light)": "@media (prefers-color-scheme: light)",
}


@pytest.mark.parametrize("value", sorted(MEDIA_FORMS))
def test_a_recognised_media_attribute_is_read_in_its_canonical_form(value: str) -> None:
    assert media_attribute(value) == MEDIA_FORMS[value]


@pytest.mark.parametrize(
    "value",
    [
        "(prefers-color-scheme: dark) and (x)",
        "(prefers-color-scheme)",
        "print and (prefers-color-scheme: dark)",
        "(prefers-color-scheme: dark) and (min-width:0) and (max-width:9px)",
        "(prefers-color-scheme: dark) and (color)",
        "(prefers-color-scheme: dark) and (min-width:calc(1px))",
        "(prefers-color-scheme: dark) and (min-width:1vw)",
        "(prefers-color-scheme: dark) and (orientation: portrait)",
        "not (prefers-color-scheme: dark) and (min-width:0)",
        "(min-width:0) or (prefers-color-scheme: dark)",
        "(prefers-color-scheme: dark) and not (min-width:0)",
        "only (prefers-color-scheme: dark)",
        "only print and (prefers-color-scheme: dark)",
        "screen only and (prefers-color-scheme: dark)",
        "(prefers-color-sche\\6d e: dark) and (min-width:0) and (x)",
        "(prefers-color-sche\\6d e: dark)",
        "(prefers-color-scheme: dark)/**/",
        "(prefers-color-scheme: dark) /*",
        "(prefers-color-scheme: no-preference)",
    ],
)
def test_a_media_attribute_naming_the_feature_otherwise_is_untrusted(value: str) -> None:
    prelude = media_attribute(value)
    assert prelude is not None
    assert set(parse_media_stylesheet(".x{color:#222}", prelude).views) == {"dark"}


@pytest.mark.parametrize("value", ["", "print", "screen", "all", "(min-width:1px)", "x}{y"])
def test_a_media_attribute_that_names_no_scheme_is_read_as_before(value: str) -> None:
    assert media_attribute(value) is None
    assert _hidden(_with_media(value, ".x{display:none}"))
    assert _shown(_with_media(value))


# --- a scheme with a size, and ``only`` before the type ----------------------------------------

ONLY_AND_SIZED = {
    "only_screen": "@media only screen and (prefers-color-scheme: dark)",
    "only_all": "@media only all and (prefers-color-scheme: dark)",
    "width_after": "@media (prefers-color-scheme: dark) and (max-width:600px)",
    "width_before": "@media (min-width: 0) and (prefers-color-scheme: dark)",
    "height": "@media (prefers-color-scheme: dark) and (min-height:20pt)",
    "screen_sized": "@media only screen and (prefers-color-scheme: dark) and (max-width:480px)",
}


@pytest.mark.parametrize("name", sorted(ONLY_AND_SIZED))
def test_only_and_a_size_feature_are_read_as_a_reading_of_the_scheme(name: str) -> None:
    prelude = ONLY_AND_SIZED[name]
    css = f"{prelude}{{.a{{color:#fff}}}}"
    sheet = parse_stylesheet(css)
    assert any(name.startswith("dark") for name in sheet.views)
    assert _hidden(_page(css))
    ordinary = f"{prelude}{{body{{background:#111;color:#eee}}.card{{background:#222}}}}"
    page = _page(ordinary, '<body><div class="card"><p>{c}</p></div></body>')
    assert _shown(page)
    assert all(name.startswith("dark") for name in parse_stylesheet(ordinary).views)


def test_a_light_scheme_with_a_size_is_a_reading_of_light() -> None:
    css = "@media (prefers-color-scheme: light) and (max-width:600px){.a{color:#fff}}"
    assert set(parse_stylesheet(css).views) == {"light", "light+(max-width: 600px)"}
    assert _hidden(_page(css))


def test_a_rule_for_a_size_that_may_hold_can_not_show_what_the_scheme_alone_hides() -> None:
    hide = f"{DARK}{{.a{{color:#fff}}}}"
    show = f"{DARK} and (min-width:600px){{.a{{color:#000!important}}}}"
    assert _hidden(_page(hide + show))
    assert _hidden(_page(show + hide))
    assert _hidden(_page(f"{show}.a{{color:#fff}}"))
    assert _shown(_page(show))


def test_a_rule_for_a_size_that_may_hold_hides_only_what_the_reading_hides() -> None:
    css = f"{DARK} and (max-width:600px){{.a{{color:#222;font-size:14px}}}}"
    assert _shown(_page(css))
    assert _hidden(_page(f"{DARK} and (max-width:600px){{.a{{font-size:0}}}}"))


def test_a_scheme_rule_that_comes_after_a_sized_one_is_in_both_readings() -> None:
    sheet = parse_stylesheet(
        f"{DARK} and (min-width:600px){{.v{{color:#111}}}}{DARK}{{.v{{color:#222}}}}"
    )
    color = sheet.views["dark+(min-width: 600px)"].style_for("p", ["v"], None).normal.color
    assert color == (0x22, 0x22, 0x22)
    assert sheet.views["dark"].style_for("p", ["v"], None).normal.color == (0x22, 0x22, 0x22)
    sheet = parse_stylesheet(
        f"{DARK}{{.v{{color:#222}}}}{DARK} and (min-width:600px){{.v{{color:#111}}}}"
    )
    assert sheet.views["dark+(min-width: 600px)"].style_for("p", ["v"], None).normal.color == (
        0x11,
        0x11,
        0x11,
    )
    assert sheet.views["dark"].style_for("p", ["v"], None).normal.color == (0x22, 0x22, 0x22)


def test_update_keeps_a_sized_reading_over_the_scheme_of_a_later_sheet() -> None:
    first = parse_stylesheet(f"{DARK} and (min-width:600px){{.v{{color:#111}}}}")
    first.update(parse_stylesheet(f"{DARK}{{.v{{color:#222}}}}"))
    assert first.views["dark+(min-width: 600px)"].style_for("p", ["v"], None).normal.color == (
        0x22,
        0x22,
        0x22,
    )
    assert first.views["dark"].style_for("p", ["v"], None).normal.color == (0x22, 0x22, 0x22)


SIZED_ATTRIBUTES = {
    "only screen and (prefers-color-scheme: dark)": "@media (prefers-color-scheme: dark)",
    "only all and (prefers-color-scheme: light)": "@media (prefers-color-scheme: light)",
    "(prefers-color-scheme: dark) and (max-width: 600px)": (
        "@media (prefers-color-scheme: dark) and (max-width: 600px)"
    ),
    "(MIN-WIDTH:0) AND (prefers-color-scheme:light)": (
        "@media (prefers-color-scheme: light) and (min-width: 0)"
    ),
    "only screen and (prefers-color-scheme: dark) and (min-height: 2pt)": (
        "@media (prefers-color-scheme: dark) and (min-height: 2pt)"
    ),
}


@pytest.mark.parametrize("value", sorted(SIZED_ATTRIBUTES))
def test_a_media_attribute_with_only_or_a_size_is_read_in_its_canonical_form(value: str) -> None:
    assert media_attribute(value) == SIZED_ATTRIBUTES[value]
    page = f'<style media="{value}">{_BASE_HIDES}</style><p class=x>{{c}}</p>'
    assert _hidden(page)


@pytest.mark.parametrize(
    "value",
    [
        "(prefers-color-scheme: dark) and (color)",
        "(prefers-color-scheme: dark) and (min-width:calc(1px))",
        "(prefers-color-scheme: dark) and (min-width:40em)",
        "(prefers-color-scheme: dark) and (max-width:25rem)",
        "(prefers-color-scheme: dark) and (max-width:600)",
        "(max-height:1ch) and (prefers-color-scheme: light)",
        "not (prefers-color-scheme: dark) and (min-width:0)",
        "only (prefers-color-scheme: dark)",
        "(prefers-color-scheme: dark) and (min-width:0) and (max-width:1px)",
    ],
)
def test_a_media_attribute_with_another_added_form_stays_untrusted(value: str) -> None:
    assert media_attribute(value) == "@media (prefers-color-scheme) and (x)"
    assert _hidden(_with_media(value))


@pytest.mark.parametrize(
    "value",
    [
        "(prefers-color-scheme:\u00a0dark)",
        "(prefers-color-scheme: dar\u212a)",
        "(prefers-color-scheme: dark)\u00a0",
        "\u00a0(prefers-color-scheme: dark)",
        "(prefers-color-scheme:\u2003dark)",
        "(prefers-color-scheme: dark)\u2028",
        "(prefers-color-scheme: dark) and\u00a0(max-width: 600px)",
        "(prefers-color-scheme: l\u0131ght)",
        "(prefers-color-scheme: \uff44ark)",
        "(prefers-color-scheme: dark)\u200b",
        "(prefers-color-scheme: dark)\u212a",
    ],
)
def test_a_media_attribute_with_a_non_ascii_character_is_never_a_recognised_form(
    value: str,
) -> None:
    assert media_attribute(value) == "@media (prefers-color-scheme) and (x)"
    assert _hidden(_with_media(value))


def test_a_media_attribute_in_full_width_letters_names_nothing_a_browser_reads() -> None:
    value = "(\uff50\uff52\uff45\uff46\uff45\uff52\uff53-color-scheme: dark)"
    assert media_attribute(value) is None


@pytest.mark.parametrize(
    "value", ["(prefers-color-scheme:\tdark)", "(PREFERS-color-scheme:\r\n\fDARK)"]
)
def test_a_media_attribute_with_ascii_blanks_and_capitals_is_recognised(value: str) -> None:
    assert media_attribute(value) == "@media (prefers-color-scheme: dark)"


def test_two_sizes_that_never_hold_together_are_two_readings() -> None:
    narrow = f"{DARK} and (max-width:600px){{.a{{color:#fff}}}}"
    wide = f"{DARK} and (min-width:601px){{.a{{color:#000!important}}}}"
    assert _hidden(_page(narrow + wide))
    assert _hidden(_page(wide + narrow))
    names = set(parse_stylesheet(narrow + wide).views)
    assert names == {"dark", "dark+(max-width: 600px)", "dark+(min-width: 601px)"}


def test_the_same_size_in_two_blocks_is_one_reading_in_source_order() -> None:
    first = f"{DARK} and (max-width:600px){{.a{{color:#fff}}}}"
    second = "@media (max-width:600px) and (prefers-color-scheme: dark){.a{color:#000}}"
    assert _shown(_page(first + second))
    assert _hidden(_page(second + first))
    assert len(parse_stylesheet(first + second).views) == 2


def test_sizes_past_a_small_count_are_not_read_as_a_cascade() -> None:
    blocks = "".join(
        f"{DARK} and (min-width:{width}px){{.s{width}{{color:#222}}}}" for width in range(1, 7)
    )
    sheet = parse_stylesheet(blocks)
    assert len(sheet.views) <= 2 * 25
    shown = [_shown(_page(blocks, f'<p class="s{width}">{{c}}</p>')) for width in range(1, 7)]
    assert shown[:MAX_SIZED_CONDITIONS] == [True] * MAX_SIZED_CONDITIONS
    assert shown[MAX_SIZED_CONDITIONS:] == [False] * (6 - MAX_SIZED_CONDITIONS)
    undo = f"{DARK}{{.a{{color:#fff}}}}" + "".join(
        f"{DARK} and (min-width:{width}px){{.b{{color:#222}}}}" for width in range(1, 6)
    )
    assert _hidden(_page(undo + f"{DARK} and (min-width:9px){{.a{{color:#000!important}}}}"))


FOUR_CONDITIONS = (
    ("min", "width", 100),
    ("max", "width", 500),
    ("min", "height", 100),
    ("max", "height", 500),
)


def test_the_readings_of_a_scheme_stay_within_the_viewport_regions_of_its_conditions() -> None:
    wide = "".join(
        f"{DARK} and (min-width:{width}px){{.a{{color:#222}}}}" for width in (100, 200, 300, 400)
    )
    assert len(parse_stylesheet(wide).views) == 5
    both = "".join(
        f"{DARK} and ({kind}-{axis}:{size}px){{.a{{color:#222}}}}"
        for kind, axis, size in FOUR_CONDITIONS
    )
    assert len(parse_stylesheet(both).views) <= 25
    both += f"{LIGHT} and (min-width:1px){{.a{{color:#222}}}}"
    assert len(parse_stylesheet(both).views) <= 2 * 25


def test_many_regions_cost_linear_time_in_the_elements() -> None:
    css = "".join(
        f"{DARK} and ({kind}-{axis}:{size}px){{.c{{color:#222}}}}"
        for kind, axis, size in FOUR_CONDITIONS
    )

    def page(count: int) -> str:
        return f"<style>{css}</style>" + '<p class="c">x</p>' * count

    assert "x" in html_to_text(page(10)).text
    assert_scales_linearly(lambda n: html_to_text(page(n)), 500, 2000)


# --- size conditions that hold together ---------------------------------------------------------


def _both(first: str, second: str, body: str = '<p class="a">{c}</p>') -> list[str]:
    """The two blocks in each order, as @media blocks and as two style elements."""
    pages = []
    for one, two in ((first, second), (second, first)):
        pages.append(_page(f"{one}{two}", body))
        sheets = ""
        for block in (one, two):
            prelude, _, rest = block.partition("{")
            sheets += (
                f'<style media="{prelude.removeprefix("@media ")}">{rest.removesuffix("}")}</style>'
            )
        pages.append(sheets + body)
    return pages


def test_two_conditions_that_hold_together_apply_together() -> None:
    text = f"{DARK} and (min-width:400px){{.a{{color:#888}}}}"
    back = f"{DARK} and (max-width:600px){{.a{{background:#888}}}}"
    for page in _both(text, back):
        assert _hidden(page)
    for alone in (text, back):
        assert _shown(_page(alone))


def test_conditions_that_never_hold_together_do_not_apply_together() -> None:
    text = f"{DARK} and (max-width:399px){{.a{{color:#888}}}}"
    back = f"{DARK} and (min-width:400px){{.a{{background:#888}}}}"
    for page in _both(text, back):
        assert _shown(page)


def test_a_chain_of_breakpoints_is_read_in_each_region() -> None:
    chain = (
        f"{DARK} and (min-width:300px){{.a{{color:#fff;background:#000}}}}"
        f"{DARK} and (min-width:600px){{.a{{background:#111}}}}"
        f"{DARK} and (min-width:900px){{.a{{color:#eee}}}}"
    )
    assert _shown(_page(chain))
    gap = chain + f"{DARK} and (min-width:450px){{.a{{background:#fff}}}}"
    assert _hidden(_page(gap))
    late = f"{DARK} and (min-width:300px){{.a{{color:#888}}}}"
    late += f"{DARK} and (min-width:600px){{.a{{background:#888}}}}"
    assert _hidden(_page(late))


def test_width_and_height_conditions_hold_together() -> None:
    wide = f"{DARK} and (min-width:400px){{.a{{color:#888}}}}"
    tall = f"{DARK} and (min-height:300px){{.a{{background:#888}}}}"
    for page in _both(wide, tall):
        assert _hidden(page)
    short = f"{DARK} and (max-height:299px){{.a{{background:#888}}}}"
    for page in _both(wide, short):
        assert _hidden(page)


def test_a_size_every_viewport_has_always_holds() -> None:
    hide = f"{DARK}{{.a{{color:#fff}}}}"
    show = f"{DARK} and (min-width:0){{.a{{color:#000!important}}}}"
    assert _shown(_page(hide + show))


def test_a_boundary_holds_at_its_own_size_and_units_are_in_pixels() -> None:
    text = f"{DARK} and (min-width:300pt){{.a{{color:#888}}}}"
    for edge in ("(max-width:400px)", "(max-width:300pt)", "(max-width:400.0px)"):
        back = f"{DARK} and {edge}{{.a{{background:#888}}}}"
        assert _hidden(_page(text + back))
    gap = f"{DARK} and (max-width:399px){{.a{{background:#888}}}}"
    assert _shown(_page(text + gap))


def test_only_px_pt_and_zero_are_trusted_sizes() -> None:
    for size in ("0", "0px", "0pt", "600px", "450pt", "600.5px"):
        css = f"{DARK} and (max-width:{size}){{.a{{color:#222}}}}"
        assert set(parse_stylesheet(css).views) == {"dark", f"dark+(max-width: {size})"}
        assert _shown(_page(css))
    for size in (
        "600",
        "0em",
        "40em",
        "40rem",
        "40ch",
        "40vw",
        "40vh",
        "10cm",
        "10mm",
        "1in",
        "1pc",
    ):
        css = f"{DARK} and (max-width:{size}){{.a{{color:#222}}}}"
        assert set(parse_stylesheet(css).views) == {"dark"}
        assert _hidden(_page(css))


def test_a_size_that_is_not_trusted_does_not_spoil_a_trusted_one_and_hides_in_its_own_block() -> (
    None
):
    px = f"{DARK} and (max-width:600px){{.a{{color:#222}}}}"
    em = f"{DARK} and (max-width:40em){{.b{{color:#222}}}}"
    page = _page(px + em, '<p class="a">{c}</p><p class="b">{c}</p>')
    assert _shown(_page(px))
    assert _hidden(_page(em, '<p class="b">{c}</p>'))
    assert set(parse_stylesheet(px + em).views) == {"dark", "dark+(max-width: 600px)"}
    hide = f"{DARK}{{.a{{color:#fff}}}}"
    show = f"{DARK} and (max-width:40em){{.a{{color:#000!important}}}}"
    assert _hidden(_page(hide + show))
    assert _hidden(_page(show + hide))
    assert html_to_text(page.replace("{c}", CANARY)).text.count(CANARY) == 1


def test_a_media_attribute_with_an_em_size_is_untrusted() -> None:
    for value in (
        "(prefers-color-scheme: dark) and (min-width: 40em)",
        "(max-width:600) and (prefers-color-scheme: dark)",
    ):
        assert media_attribute(value) == "@media (prefers-color-scheme) and (x)"
        assert _hidden(_with_media(value))


# --- the deadline (L-13) while the readings are built -------------------------------------------


def _many_readings(rules: int) -> str:
    """Four size conditions of one scheme, each holding ``rules // 4`` rules."""
    return "".join(
        f"{DARK} and ({kind}-{axis}:{size}px){{"
        + "".join(f".r{n}{{color:#222}}" for n in range(index, rules, 4))
        + "}"
        for index, (kind, axis, size) in enumerate(FOUR_CONDITIONS)
    )


def test_building_the_readings_asks_for_the_deadline() -> None:
    sheet = parse_stylesheet(_many_readings(20000))
    calls: list[int] = []

    def expired() -> bool:
        calls.append(1)
        return len(calls) > 3

    with pytest.raises(Expired):
        sheet.build_views(expired)
    assert len(calls) > 3
    assert sheet._views is None


def test_a_sheet_whose_readings_outlast_the_deadline_gives_no_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    building: list[bool] = []
    build = Sheet._build_views

    def spy(self: Sheet, expired: Callable[[], bool] | None) -> dict[str, Sheet]:
        building.append(expired is not None)
        return build(self, expired)

    monkeypatch.setattr(Sheet, "_build_views", spy)
    page = f"<style>{_many_readings(2000)}</style><p>{CANARY}</p>"
    assert CANARY in html_to_text(page).text

    building.clear()
    result = html_to_text(page, expired=lambda: bool(building) and all(building))
    assert building == [True]
    assert CANARY not in result.text
    assert NOTE_LIMIT_DEADLINE in result.notes


def test_a_size_in_non_ascii_digits_is_untrusted_and_never_fails_the_parse() -> None:
    for size in ("\u0660px", "\u0666\u0660\u0660px", "\uff16\uff10\uff10px"):
        result = html_to_text(
            _page(f"{DARK} and (max-width: {size}){{.a{{color:#222}}}}").replace("{c}", CANARY)
        )
        assert CANARY not in result.text
        assert NOTE_HIDDEN in result.notes
        assert NOTE_PARSE_FAILED not in result.notes


def test_a_later_block_in_a_form_a_browser_rejects_cannot_undo_a_dark_hide() -> None:
    hide = f".x{{color:#000;background:#fff}}{DARK}{{.x{{color:#fff}}}}"
    for form in ("(prefers-color-scheme:\u00a0dark)", "(prefers-color-scheme: dar\u212a)"):
        page = _page(f"{hide}@media {form}{{.x{{color:#000}}}}", '<p class="x">{c}</p>')
        assert _hidden(page)


# --- what a reading holds -------------------------------------------------------------------


def _named_in_a_block(top_level: int) -> Sheet:
    names = ",".join(f".c{n}" for n in range(top_level))
    css = "".join(f".c{n}{{color:#000;font-size:9px}}" for n in range(top_level))
    css += "".join(
        f"{DARK} and ({kind}-{axis}:{size}px){{.x{{color:#222}}}}"
        for kind, axis, size in FOUR_CONDITIONS
    )
    return parse_stylesheet(css + f"{DARK}{{{names}{{color:#222}}}}")


def _rule_reads(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    reads: list[int] = []
    rule_parts = css_module._rule_parts

    def counted(style: Style, position: int) -> tuple[Style, css_module._Entries]:
        reads.append(position)
        return rule_parts(style, position)

    monkeypatch.setattr(css_module, "_rule_parts", counted)
    return reads


def test_a_reading_reads_only_the_block_rules_on_a_selector_it_looks_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for top_level in (500, 4000):
        sheet = _named_in_a_block(top_level)
        reads = _rule_reads(monkeypatch)
        views = sheet.views
        assert len(views) > 4
        assert len(reads) <= top_level + 1  # the top-level rules, once, not once a reading
        assert sum(len(view._resolved) for view in views.values()) == 0
        reads.clear()
        for view in views.values():
            view.style_for("p", ["c7"], None)
        assert len(reads) <= len(views)
        assert sum(len(view._resolved) for view in views.values()) <= len(views)


def test_many_rules_on_one_selector_that_blocks_name_cost_a_reading_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def sheet(count: int) -> Sheet:
        css = f"{DARK}{{.c{{color:#222}}}}" + f"{LIGHT}{{.c{{color:#333}}}}"
        css += "".join(
            f"{DARK} and ({kind}-{axis}:{size}px){{.c{{color:#444}}}}"
            for kind, axis, size in FOUR_CONDITIONS
        )
        return parse_stylesheet(css + ".c{color:#000}" * count)

    reads = _rule_reads(monkeypatch)
    counts = []
    for count in (1000, 8000):
        reads.clear()
        built = sheet(count)
        views = built.views
        reads.clear()
        for view in views.values():
            view.style_for("p", ["c"], None)
        counts.append(len(reads))
    assert counts[0] == counts[1] <= 5 * len(views)


def test_a_selector_no_block_names_is_read_from_the_sheet() -> None:
    sheet = _named_in_a_block(50)
    for view in sheet.views.values():
        assert view.style_for("p", ["x"], None) != sheet.style_for("p", ["x"], None)
        assert view.style_for("p", ["c7"], None).normal.color is not None
    plain = parse_stylesheet(".a{color:#000}" + f"{DARK}{{.b{{color:#fff}}}}")
    for view in plain.views.values():
        assert view.style_for("p", ["a"], None) == plain.style_for("p", ["a"], None)
        assert view._resolved == {}


def test_a_rule_on_a_selector_a_block_names_applies_in_the_readings_it_belongs_to() -> None:
    sheet = _named_in_a_block(20)
    for view in sheet.views.values():
        assert view.style_for("p", ["c7"], None).normal.color is not None
    assert sheet.style_for("p", ["c7"], None).normal.color is not None
    assert sheet.style_for("p", ["x"], None).normal.color is None
    colours = {
        label: view.style_for("p", ["x"], None).normal.color for label, view in sheet.views.items()
    }
    assert any(colours.values())
    assert all(colour is not None for label, colour in colours.items() if "(" in label)


# --- a comment in a math function, read where a block holds it ---------------------------------

COMMENT_IN_MATH = (
    "calc(20px/**/+2px)",
    "calc(20px /**/ + 2px)",
    "calc(20px/**/+/**/2px)",
    "min(30px,20px/**/+/**/2px)",
    "clamp(16px,calc(20px/**/+/**/2px),24px)",
    "-moz-calc(20px/**/+/**/2px)",
)


def _sized(rule: str) -> dict[str, str]:
    return {
        "top_level": _page(rule),
        "in_a_block": _page(f"{DARK}{{{rule}}}"),
        "after_a_nested_block": _page(f"{DARK}{{@supports (x:y){{.b{{color:#222}}}}{rule}}}"),
        "after_a_style_rule": _page(f"{DARK}{{.b{{color:#222}}{rule}}}"),
        "in_a_sized_block": _page(f"{DARK} and (max-width:600px){{{rule}}}"),
        "in_a_style_media": f'<style media="(prefers-color-scheme: dark)">{rule}</style>'
        '<p class="a">{c}</p>',
    }


@pytest.mark.parametrize("value", COMMENT_IN_MATH)
def test_a_comment_in_math_hides_where_a_block_holds_the_rule(value: str) -> None:
    for place, page in _sized(f".a{{font-size:{value}}}").items():
        assert _hidden(page), place
    for place, page in _sized(".a{font-size:calc(20px + 2px)}").items():
        assert _shown(page), place


# --- a character the cleaner drops or changes, in a prelude or a media value ---------------------

CLEANED = (
    "\u200b",
    "\ufeff",
    "\u202e",
    "\u00ad",
    "\u3164",
    "\ufe0f",
    "\x00",
    "\x01",
    "\x0b",
    "\x7f",
    "\x85",
)
SPELLINGS = (
    "(prefers-color-scheme:{c}dark)",
    "(prefers-color-{c}scheme: dark)",
    "(prefers-color-scheme: da{c}rk)",
    "(prefers-color-scheme: dark){c}and (min-width: 0px)",
    "{c}(prefers-color-scheme: dark)",
    "(prefers-color-scheme: dark) and (min-width:{c}0px)",
)
_UNDONE = f".x{{color:#000;background:#fff}}{DARK}{{.x{{color:#fff}}}}"
_X = '<p class="x">{c}</p>'


@pytest.mark.parametrize("char", CLEANED)
@pytest.mark.parametrize("spelling", SPELLINGS)
def test_a_character_the_cleaner_drops_in_a_prelude_does_not_make_it_a_reading(
    spelling: str, char: str
) -> None:
    condition = spelling.format(c=char)
    assert _hidden(f"<style>{_UNDONE}@media {condition}{{.x{{color:#000}}}}</style>{_X}")
    assert _hidden(
        f"<style>{_UNDONE}</style><style media='{condition}'>.x{{color:#000}}</style>{_X}"
    )
    assert _hidden(
        f'<style>{_UNDONE}</style><style media="{condition}">.x{{color:#000}}</style>{_X}'
    )


@pytest.mark.parametrize("char", CLEANED)
def test_a_character_the_cleaner_drops_in_the_at_keyword_does_not_make_a_reading(char: str) -> None:
    undo = f"@me{char}dia (prefers-color-scheme: dark){{.x{{color:#000}}}}"
    assert _hidden(f"<style>{_UNDONE}{undo}</style>{_X}")


def test_the_cleaner_still_strips_what_is_outside_a_prelude() -> None:
    page = f"<style>{_UNDONE}</style><p>a\u200bb\x01c</p>"
    text = html_to_text(page).text
    assert "a b" not in text
    assert "ab" in text.replace(" ", "")
    assert "\ufffd" not in text
    ordinary = f"<style media='(prefers-color-scheme: dark)'>.y{{color:#fff}}</style>{_X}"
    assert _shown(ordinary)


@pytest.mark.parametrize(
    "unit", ['<style "', "<style>@", "<style>@a\u200b;", "<style a='>@a\u200b;", "<style></style"]
)
def test_marking_what_the_cleaner_changes_costs_linear_time(unit: str) -> None:
    assert_scales_linearly(lambda n: mark_cleaned_in_styles(unit * n), 5000, 20000)


def test_a_block_naming_many_selectors_costs_linear_time_in_them() -> None:
    def page(count: int) -> str:
        names = ",".join(f".c{n}" for n in range(count))
        css = "".join(f".c{n}{{color:#000}}" for n in range(count))
        css += "".join(
            f"{DARK} and ({kind}-{axis}:{size}px){{.x{{color:#222}}}}"
            for kind, axis, size in FOUR_CONDITIONS
        )
        return f"<style>{css}{DARK}{{{names}{{color:#222}}}}</style><p class='c1'>x</p>"

    assert "x" in html_to_text(page(50)).text
    assert_scales_linearly(lambda n: html_to_text(page(n)), 1000, 4000)


PRELUDES = (
    "@media /*{*/(prefers-color-scheme:{c}dark)",
    "@media (prefers-color-scheme: dark) and /*}*/ (min-width:{c}0px)",
    "{c}@media (prefers-color-scheme: dark)",
    "@{c}media (prefers-color-scheme: dark)",
    '@media "{;"(prefers-color-scheme:{c}dark)',
    "@media (prefers-color-scheme: dark)/*;*/{c}",
)
START_TAGS = (
    "<style{c}>",
    "<{c}style>",
    "<sty{c}le>",
    "<style{c} media='(prefers-color-scheme: dark)'>",
    "<STYLE{c} media='(prefers-color-scheme: dark)'>",
)
_UNDO_RULE = ".x{color:#000}"


@pytest.mark.parametrize("char", CLEANED)
@pytest.mark.parametrize("prelude", PRELUDES)
def test_a_cleaned_character_anywhere_in_an_at_rule_does_not_make_a_reading(
    prelude: str, char: str
) -> None:
    undo = f"{prelude.replace('{c}', char)}{{{_UNDO_RULE}}}"
    assert _hidden(f"<style>{_UNDONE}{undo}</style>{_X}")


@pytest.mark.parametrize("char", CLEANED)
@pytest.mark.parametrize("tag", START_TAGS)
def test_a_cleaned_character_in_a_style_tag_does_not_make_it_a_sheet(tag: str, char: str) -> None:
    page = f"<style>{_UNDONE}</style>{tag.replace('{c}', char)}{_UNDO_RULE}</style>{_X}"
    assert not _shown(page)


@pytest.mark.parametrize("char", CLEANED)
@pytest.mark.parametrize(
    "before", ["<!-- <style -->", "<!-- <style", "<p title='<style'>", "<style <style"]
)
def test_a_style_start_tag_inside_an_earlier_span_is_still_marked(before: str, char: str) -> None:
    media = f"(prefers-color-scheme:{char}dark)"
    page = f"<style>{_UNDONE}</style>{before}<style media='{media}'>{_UNDO_RULE}</style>{_X}"
    assert not _shown(page)
    sheet = f"{before}<style>{_UNDONE}@media {media}{{{_UNDO_RULE}}}</style>{_X}"
    assert not _shown(sheet)


# --- the deadline (L-13) while a selector is looked up --------------------------------------


def test_a_lookup_that_folds_many_block_rules_asks_for_the_deadline() -> None:
    css = "".join(f"{DARK}{{.c{{color:#22{n % 10}}}}}" for n in range(5000))
    sheet = parse_stylesheet(css)
    armed: list[bool] = []
    sheet.build_views(lambda: bool(armed))
    armed.append(True)
    view = sheet.views["dark"]
    with pytest.raises(Expired):
        view.style_for("p", ["c"], None)
    assert view._resolved == {}


def test_many_top_level_rules_on_a_block_named_selector_are_merged_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    blocks = (
        "".join(
            f"{DARK} and ({kind}-{axis}:{size}px){{.c{{color:#222}}}}"
            for kind, axis, size in FOUR_CONDITIONS
        )
        + f"{LIGHT} and (min-width:1px){{.c{{color:#222}}}}{DARK}{{.c{{color:#222}}}}"
    )
    sheet = parse_stylesheet(blocks + ".c{color:#000}" * 20000)
    reads = _rule_reads(monkeypatch)
    views = sheet.views
    assert len(views) > 8
    assert len(reads) <= 20001
    reads.clear()
    for view in views.values():
        view.style_for("p", ["c"], None)
    assert len(reads) <= 5 * len(views)


def test_a_sheet_with_many_rules_on_a_block_named_selector_ends_at_the_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    built: list[bool] = []
    build = Sheet.build_views

    def after(self: Sheet, expired: Callable[[], bool] | None = None) -> dict[str, Sheet]:
        views = build(self, expired)
        built.append(True)
        return views

    monkeypatch.setattr(Sheet, "build_views", after)
    blocks = (
        "".join(
            f"{DARK} and ({kind}-{axis}:{size}px){{.a{{color:#000}}}}"
            for kind, axis, size in FOUR_CONDITIONS
        )
        + f"{DARK}{{.a{{color:#000}}}}{LIGHT}{{.a{{color:#000}}}}"
    )
    reads = _rule_reads(monkeypatch)
    page = f"<style>{blocks}{'.a{color:#000}' * 30000}</style>" + "<p class=a>x</p>" * 2000
    result = html_to_text(page, expired=lambda: bool(built))
    assert NOTE_LIMIT_DEADLINE in result.notes
    assert result.text.count("x") < 2000
    assert len(reads) <= 2 * 30000 + 100


@pytest.mark.parametrize("char", CLEANED)
@pytest.mark.parametrize(
    "tag",
    [
        '<style title="</style>" media="(prefers-color-scheme:{c}dark)">',
        "<style title='</style>' media='(prefers-color-scheme:{c}dark)'>",
        '<style title="</style >" data-x=\'</style/\' media="(prefers-color-scheme:{c}dark)">',
    ],
)
def test_an_end_tag_in_a_quoted_attribute_does_not_end_the_span(tag: str, char: str) -> None:
    page = f"<style>{_UNDONE}</style>{tag.replace('{c}', char)}{_UNDO_RULE}</style>{_X}"
    assert not _shown(page)


@pytest.mark.parametrize("char", CLEANED)
@pytest.mark.parametrize(
    "text", ["</ style>", "</s-tyle>", "</stylex>", "</style\u200b>", "</sty/**/le>", "</styl>"]
)
@pytest.mark.parametrize("where", ["/* {t} */", "a{{content:'{t}'}}", "@x '{t}';"])
def test_what_a_browser_reads_as_text_does_not_end_the_span(
    text: str, where: str, char: str
) -> None:
    filler = where.replace("{t}", text)
    undo = f"@media (prefers-color-scheme:{char}dark){{{_UNDO_RULE}}}"
    assert not _shown(f"<style>{_UNDONE}{filler}{undo}</style>{_X}")


@pytest.mark.parametrize("char", CLEANED)
def test_an_ordinary_selector_and_the_value_it_matches_are_cleaned_alike(
    char: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    pages = [
        f'<style>.x{char}{{display:none}}</style><p class="x{char}">{{c}}</p>',
        f'<style>#x{char}{{display:none}}</style><p id="x{char}">{{c}}</p>',
        f'<style>p.x{char}y{{display:none}}</style><p class="x{char}y">{{c}}</p>',
        f"<style>.a{{color:#fff;background:#fff}}.x{char}{{color:#000}}</style>"
        f'<p class="a x{char}">{{c}}</p>',
    ]
    marked = [html_to_text(page.replace("{c}", CANARY)) for page in pages]
    monkeypatch.setattr(html_module, "mark_cleaned_in_styles", lambda source: source)
    assert marked == [html_to_text(page.replace("{c}", CANARY)) for page in pages]
    if char == "\u200b":
        assert _hidden(pages[0]) and _hidden(pages[2])


@pytest.mark.parametrize("char", CLEANED)
@pytest.mark.parametrize("title", ['title="</style>"', "title='</style >'", 'title="</style/>"'])
def test_an_end_tag_in_a_quoted_attribute_does_not_end_the_content_span(
    title: str, char: str
) -> None:
    undo = f"@media (prefers-color-scheme:{char}dark){{{_UNDO_RULE}}}"
    assert not _shown(f"<style>{_UNDONE}</style><style {title}>{undo}</style>{_X}")
