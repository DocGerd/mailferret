"""Text hidden only under ``@media (prefers-color-scheme: ...)`` is judged in that reading (T-04).

Rules in a recognised block form a second reading of the style sheet; a form not recognised that
names the feature may apply in either. Text hidden in any reading is hidden.
"""

from __future__ import annotations

import pytest

from mailferret.content.css import Sheet, parse_stylesheet
from mailferret.content.html import NOTE_HIDDEN, html_to_text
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
    "no_preference": _in("@media (prefers-color-scheme: no-preference)", ".a{color:#fff}"),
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
    "(min-width:0) and (prefers-color-scheme: dark)",
    "(prefers-color-scheme: dark) and (min-width:0)",
    "(prefers-color-scheme: dark) and (max-width:99999px)",
    "only screen and (prefers-color-scheme: dark)",
    "screen and (prefers-color-scheme: dark) and (min-width:0)",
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
    "(prefers-color-scheme: light) and (min-width:0)",
    "(prefers-color-scheme:dark)(min-width:0)",
    "(prefers-color-scheme = dark)",
    "(prefers-color-scheme: dark) and (prefers-color-scheme: light)",
    "((prefers-color-scheme: dark))",
    "(width > 0) and (prefers-color-scheme: dark)",
    "print and (prefers-color-scheme: dark)",
    "(PREFERS-COLOR-SCHEME: dark) and (min-width:0)",
    "(prefers-color-sche\\6d e: dark) and (min-width:0)",
]


@pytest.mark.parametrize("condition", UNRECOGNISED)
def test_an_unrecognised_condition_naming_the_feature_applies_in_both_readings(
    condition: str,
) -> None:
    css = f"@media {condition}{{.a{{color:#fff}}}}"
    assert set(parse_stylesheet(css).views) == {"dark", "light"}
    assert _hidden(_page(css))


NESTED = {
    "supports": "@supports (display:block){%s{.a{color:#fff}}}",
    "layer": "@layer x{%s{.a{color:#fff}}}",
    "container": "@container (min-width:0){%s{.a{color:#fff}}}",
    "media_in_media": "@media (min-width:0){%s{.a{color:#fff}}}",
    "dark_in_dark": f"{DARK}{{%s{{.a{{color:#fff}}}}}}",
    "light_in_dark": f"{LIGHT}{{%s{{.a{{color:#fff}}}}}}",
    "escaped_in_supports": "@supports (display:block){@media (prefers-color-sche\\6d e: dark)"
    "{.a{color:#fff}}}",
}


@pytest.mark.parametrize("name", sorted(NESTED))
def test_a_nested_rule_naming_the_feature_applies_in_both_readings(name: str) -> None:
    css = NESTED[name] % DARK if "%s" in NESTED[name] else NESTED[name]
    assert set(parse_stylesheet(css).views) == {"dark", "light"}
    assert _hidden(_page(css))


def test_a_block_nested_in_a_dark_block_applies_in_both_readings() -> None:
    css = f"{DARK}{{@media (min-width:0){{.a{{color:#fff}}}}}}"
    assert set(parse_stylesheet(css).views) == {"dark", "light"}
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
    result = html_to_text(_many(50))
    assert NOTE_HIDDEN not in result.notes or "x" not in result.text
    assert_scales_linearly(lambda n: html_to_text(_many(n)), 500, 2000)


def test_a_dark_block_costs_a_bounded_multiple_of_the_same_page_without_it() -> None:
    rules = 1500
    css = "".join(f".c{i}{{color:#eee}}" for i in range(rules))
    body = "".join(f'<p class="c{i}">x</p>' for i in range(rules))
    plain = f"<style>{css}</style>{body}"
    dark = f"<style>{DARK}{{{css}}}</style>{body}"
    assert_costs_at_most(lambda: html_to_text(dark), lambda: html_to_text(plain), 6.0)


def test_deeply_nested_blocks_in_a_dark_block_cost_linear_time() -> None:
    def page(depth: int) -> str:
        inner = "@media (min-width:0){" * depth + ".a{color:#fff}" + "}" * depth
        return _page(f"{DARK}{{{inner}}}")

    assert _hidden(page(200))
    assert_scales_linearly(lambda n: html_to_text(page(n)), 1000, 4000)


def test_an_unclosed_block_and_stray_braces_never_raise() -> None:
    for css in (f"{DARK}{{.a{{color:#fff}}", f"{DARK}}}}}{{{{{{", f"{DARK}{{{{{{{{"):
        assert html_to_text(_page(css).replace("{c}", "x")).text is not None
