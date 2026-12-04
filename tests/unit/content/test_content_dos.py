"""Bounded work on hostile HTML: backdrop colours (L-46), numbers, blank runs, the deadline (L-13).

Inputs are built here; every size is chosen so that the unmitigated code fails fast on a bound,
not by running for minutes.
"""

from __future__ import annotations

import re
import tracemalloc
from collections.abc import Callable, Iterable
from fractions import Fraction
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from mailferret.content import css
from mailferret.content import html as html_module
from mailferret.content.css import (
    UNKNOWN,
    Backdrop,
    Shade,
    evaluate,
    over,
    oversized,
    parse_declarations,
    parse_stylesheet,
)
from mailferret.content.extractors import extract_text
from mailferret.content.html import (
    NOTE_HIDDEN,
    NOTE_LIMIT_DEADLINE,
    _resolve_backdrop,
    _tidy,
    html_to_text,
)
from mailferret.content.html_notes import HTML_NOTES
from mailferret.content.mime import PartInfo
from mailferret.limits import CHECK_INTERVAL, MAX_BACKDROP_COLOURS
from mailferret.query.message_text import Notes, render_part
from tests.unit.content.timing import assert_costs_at_most, assert_scales_linearly, cpu_budget

CAP = MAX_BACKDROP_COLOURS
CORNERS = [(r, g, b) for r in (0, 255) for g in (0, 255) for b in (0, 255)]
CANARY = "MAILFERRET-CANARY"


def _translucent(count: int, *, seed: int = 0) -> list[str]:
    return [f"rgba({seed},{i % 256},{i // 256},.5)" for i in range(count)]


def _opaque(count: int) -> list[str]:
    return [f"rgb({i % 256},{i // 256 % 256},{i // 65536})" for i in range(count)]


def _gradient(stops: list[str]) -> str:
    return "linear-gradient(" + ", ".join(stops) + ")"


def _background(value: str) -> Any:
    declarations, _ = parse_declarations("background:" + value)
    return evaluate(declarations).background


def _overlays(count: int, alpha: int = 1) -> Backdrop:
    return Backdrop(overlays=frozenset((255, 255, i % 256, alpha) for i in range(count)))


def _opaque_set(count: int) -> Backdrop:
    return Backdrop(opaque=frozenset((250, 250, i) for i in range(count)))


# --- L-46: the backdrop colour set --------------------------------------------------------


def test_stacked_translucent_gradients_become_unknown_not_a_flood() -> None:
    layer = _gradient([f"rgba({r},{g},{b},.5)" for r, g, b in CORNERS])
    with cpu_budget(3):
        assert _background(", ".join([layer] * 6)) == UNKNOWN


def test_a_few_ordinary_layers_stay_exact() -> None:
    layer = _gradient(["rgba(0,0,0,.1)", "rgba(0,0,0,.4)", "rgba(255,255,255,.2)"])
    known = _background(", ".join([layer] * 3) + ", #123")
    assert isinstance(known, frozenset) and 1 < len(known) < CAP // 2
    assert _background(_gradient(["#ff6600", "#ffcc00", "#ff6600"])) == frozenset(
        {(255, 102, 0), (255, 204, 0)}
    )


def test_a_gradient_with_more_stops_than_the_cap_is_read_no_further() -> None:
    assert css._gradient_backdrop(_gradient(_opaque(CAP + 1))) == UNKNOWN
    assert isinstance(css._gradient_backdrop(_gradient(_opaque(CAP))), Backdrop)


def test_one_gradient_with_more_stops_than_the_cap_is_unknown() -> None:
    assert _background(_gradient(_opaque(CAP + 1))) == UNKNOWN
    assert _background(_gradient(_translucent(CAP + 1))) == UNKNOWN
    assert len(_background(_gradient(_opaque(CAP)))) == CAP


def test_a_gradient_in_a_style_sheet_stops_at_the_cap_too() -> None:
    sheet = parse_stylesheet(f".a{{background:{_gradient(_opaque(50_000))}}}")
    assert sheet.style_for("p", ["a"], None).background == UNKNOWN


def test_over_counts_the_blends_not_only_the_result() -> None:
    # Blends of faint overlays over near-white colours collapse onto a few results, but the
    # work is the product of the operands.
    top, bottom = _overlays(CAP // 2 + 1), _opaque_set(CAP // 2 + 1)
    assert not oversized(top) and not oversized(bottom)
    assert over(top, bottom) == UNKNOWN
    assert isinstance(over(_overlays(2), _opaque_set(3)), Backdrop)


def test_over_refuses_an_operand_past_the_cap_even_where_it_would_not_be_used() -> None:
    assert over(_opaque_set(CAP + 1), Backdrop(clear=True)) == UNKNOWN
    assert over(_opaque_set(1), _opaque_set(CAP + 1)) == UNKNOWN


def test_over_refuses_a_result_past_the_cap_that_the_blend_count_allowed() -> None:
    top = Backdrop(
        opaque=frozenset((0, i, 200) for i in range(CAP - 28)),
        overlays=frozenset((i, 0, 0, 128) for i in range(20)),
    )
    bottom = _opaque_set(6)
    assert not oversized(top) and not oversized(bottom)
    assert CAP >= 20 * 6
    assert over(top, bottom) == UNKNOWN


def test_a_set_at_the_cap_is_allowed_and_one_past_it_is_not() -> None:
    assert not oversized(_opaque_set(CAP))
    assert oversized(_opaque_set(CAP + 1))
    mixed = Backdrop(opaque=_opaque_set(CAP).opaque, overlays=frozenset({(1, 2, 3, 4)}))
    assert oversized(mixed)


def test_layers_that_each_fit_but_not_together_are_unknown() -> None:
    half = _gradient(_opaque(CAP // 2 + 1))
    assert _background(f"{_gradient(_translucent(CAP // 2 + 1))}, {half}") == UNKNOWN
    assert len(_background(f"{half}, #fff")) == CAP // 2 + 2


def test_a_colour_under_a_gradient_at_the_cap_is_counted_too() -> None:
    assert len(_background(_gradient(_opaque(CAP - 1)) + ", #abcdef")) == CAP
    assert _background(_gradient(_opaque(CAP)) + ", #abcdef") == UNKNOWN


def test_nested_elements_cannot_grow_the_inherited_set_past_the_cap() -> None:
    declared = Backdrop(overlays=frozenset((i, 255 - i, 7, 128) for i in range(0, 40, 10)))
    inherited: Any = None
    for _ in range(40):
        inherited = _resolve_backdrop(declared, inherited)
        if isinstance(inherited, frozenset):
            assert len(inherited) <= CAP
    assert inherited == UNKNOWN


def test_an_element_result_past_the_cap_is_refused_though_the_blend_count_fits() -> None:
    declared = Backdrop(
        opaque=frozenset((0, i, 200) for i in range(CAP - 28)),
        overlays=frozenset((i, 0, 0, 128) for i in range(20)),
    )
    assert _resolve_backdrop(declared, frozenset((250, 250, i) for i in range(6))) == UNKNOWN


def test_the_blends_of_one_element_are_counted_before_they_are_made() -> None:
    inherited = frozenset((250, 250, i) for i in range(CAP // 2 + 1))
    assert _resolve_backdrop(_overlays(CAP // 2 + 1), inherited) == UNKNOWN
    small = _resolve_backdrop(_overlays(2), frozenset({(250, 250, 1), (250, 250, 2)}))
    assert small != UNKNOWN


def test_a_deep_chain_of_translucent_boxes_is_hidden_and_noted_quickly() -> None:
    stops = _gradient(["rgba(0,0,0,.2)", "rgba(10,0,0,.3)", "rgba(0,10,0,.4)", "rgba(0,0,10,.5)"])
    chain = f'<div style="background:{stops}">' * 30
    source = f'{chain}<p style="color:#fff">{CANARY}</p>' + "</div>" * 30
    with cpu_budget(3):
        result = html_to_text(source)
    assert CANARY not in result.text and NOTE_HIDDEN in result.notes


def test_text_over_a_backdrop_past_the_cap_is_hidden_and_noted() -> None:
    layer = _gradient([f"rgba({r},{g},{b},.5)" for r, g, b in CORNERS])
    past = html_to_text(
        f'<div style="background:{", ".join([layer] * 6)}"><p style="color:#fff">{CANARY}</p></div>'
    )
    assert CANARY not in past.text and NOTE_HIDDEN in past.notes
    under = html_to_text(
        f'<div style="background:{layer}, #123"><p style="color:#fff">{CANARY}</p></div>'
    )
    assert CANARY in under.text and under.notes == ()


def _at_cap(children: int, *, behind: bool = True) -> str:
    side = int(CAP**0.5)
    child = f'<span style="background:{_gradient(_translucent(side))}">x</span>'
    parent = f'<div style="background:{_gradient(_opaque(side))}">' if behind else "<div>"
    return parent + child * children + "</div>"


def test_a_backdrop_at_the_cap_costs_a_bounded_amount_per_node(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    counts = {"blend": 0, "zone": 0}
    real_blend, real_zone = html_module.blend, css._zone

    def blend(top: tuple[int, ...], base: Shade) -> Shade:
        counts["blend"] += 1
        return real_blend(top, base)

    def zone(backdrop: Shade) -> tuple[int, int]:
        counts["zone"] += 1
        return real_zone(backdrop)

    monkeypatch.setattr(html_module, "blend", blend)
    monkeypatch.setattr(css, "_zone", zone)
    hostile, plain = _at_cap(1000), _at_cap(1000, behind=False)
    result = html_to_text(hostile)
    assert result.text.count("x") > 0 or NOTE_HIDDEN in result.notes
    assert 0 < counts["blend"] <= 1000 * CAP and 0 < counts["zone"] <= 1001 * CAP
    monkeypatch.undo()
    assert_costs_at_most(lambda: html_to_text(hostile), lambda: html_to_text(plain), 4)
    assert_scales_linearly(lambda count: html_to_text(_at_cap(count)), 250, 1000)


# --- judging text on many backdrop colours (#310) -------------------------------------------


def _light(count: int) -> str:
    return _gradient([f"rgb({192 + i % 64},{255 - i % 64},{224 + i % 32})" for i in range(count)])


def _spans(count: int, colour: Callable[[int], str] | None = None) -> str:
    paint = colour or (lambda i: f"#{i % 64:02x}{i // 64 % 64:02x}00")
    return "".join(f'<span style="color:{paint(i)}">t</span>' for i in range(count))


def _siblings(count: int, own: str) -> str:
    return "".join(
        f'<p style="{own.format(i % 9)}background:rgba(255,255,{i % 256},.3)">t</p>'
        for i in range(count)
    )


def test_text_on_a_wide_gradient_costs_no_more_than_on_none() -> None:
    plain = _spans(4000)
    wide = f'<div style="background:{_light(CAP - 8)}">{plain}</div>'
    assert html_to_text(wide).text.count("t") == 4000
    assert_costs_at_most(lambda: html_to_text(wide), lambda: html_to_text(plain), 2)


@pytest.mark.parametrize(
    "wrap",
    [
        '<div style="opacity:.99;background:rgba(255,250,255,.2)">{}</div>',
        "{}",
    ],
)
def test_faded_or_translucent_text_on_a_wide_gradient_costs_a_bounded_multiple(
    wrap: str,
) -> None:
    def alpha(i: int) -> str:
        return f"rgba(0,0,{i % 256},.{50 + i % 49})"

    plain = _spans(4000)
    text = plain if "opacity" in wrap else _spans(4000, alpha)
    hostile = f'<div style="background:{_light(CAP // 2)}">' + wrap.format(text) + "</div>"
    assert html_to_text(hostile).text.count("t") == 4000
    assert_costs_at_most(lambda: html_to_text(hostile), lambda: html_to_text(plain), 4)


@pytest.mark.parametrize("own", ["opacity:.9{};", ""])
def test_layers_that_each_fade_or_tint_a_wide_gradient_cost_a_bounded_multiple(own: str) -> None:
    hostile = f'<div style="background:{_light(CAP // 2)}">{_siblings(2000, own)}</div>'
    plain = _siblings(2000, "")
    assert html_to_text(hostile).text.count("t") == 2000
    assert_costs_at_most(lambda: html_to_text(hostile), lambda: html_to_text(plain), 8)

    def work(count: int) -> object:
        backdrop = _light(CAP // 2)
        return html_to_text(f'<div style="background:{backdrop}">{_siblings(count, own)}</div>')

    assert_scales_linearly(work, 500, 2000)


# --- numbers and blank runs -----------------------------------------------------------------


def test_a_long_digit_run_in_an_svg_size_is_matched_in_linear_time() -> None:
    with cpu_budget(0.5):
        assert html_module._USER_UNITS.fullmatch("0" * 12_000 + "1%") is None
        assert html_module._USER_UNITS.fullmatch("0" * 12_000 + "1px") is not None


def test_the_svg_size_regex_reads_what_it_always_did() -> None:
    for text in ("100", "100.", ".5", "1e2", "+5px", "-3", "1.5e1", "100.5px"):
        assert html_module._USER_UNITS.fullmatch(text) is not None, text
    for text in ("", ".", "1e", "5%", "px", "1..2", "1.2.3"):
        assert html_module._USER_UNITS.fullmatch(text) is None, text


def test_a_digit_run_just_under_the_attribute_bound_is_cheap_and_still_compared() -> None:
    run = "0" * 8000
    source = f'<svg width="{run}1%" height="1" viewBox="0 0 1 1"><text>{CANARY}</text></svg>'
    with cpu_budget(1):
        result = html_to_text(source)
    assert CANARY in result.text or NOTE_HIDDEN in result.notes
    sized = f'<svg width="{run}1" height="1" viewBox="0 0 1 1"><text>{CANARY}</text></svg>'
    assert CANARY in html_to_text(sized).text


@pytest.mark.parametrize("name", ["width", "height", "viewbox", "fill", "opacity", "transform"])
def test_an_overlong_svg_attribute_hides_the_element(name: str) -> None:
    value = "0" * 9000 + "1"
    source = f'<svg width="1" height="1" viewBox="0 0 1 1"><text {name}="{value}">{CANARY}</text>'
    outer = f'<svg {name}="{value}" width="1" height="1">'
    shown = html_to_text(f'<svg width="1" height="1" viewBox="0 0 1 1"><text>{CANARY}</text></svg>')
    assert CANARY in shown.text
    result = html_to_text(source + "</svg>")
    assert CANARY not in result.text and NOTE_HIDDEN in result.notes
    assert CANARY not in html_to_text(f"{outer}<text>{CANARY}</text></svg>").text


def test_the_math_token_regex_is_linear_on_digit_runs() -> None:
    with cpu_budget(0.5):
        assert css._MATH_TOKEN.fullmatch("0" * 12_000 + ")") is None


def test_a_long_run_of_spaces_in_pre_is_tidied_in_linear_time() -> None:
    source = "<pre>a" + " " * 60_000 + "b</pre>"
    with cpu_budget(1):
        result = html_to_text(source)
    assert result.text.startswith("a") and result.text.endswith("b")
    with cpu_budget(1):
        assert _tidy("a" + "\t" * 60_000 + "\nb") == "a\nb"


_OLD_BLANK_RUN = re.compile(r"[ \t]+\n")
_OLD_NEWLINES = re.compile(r"\n{3,}")


@settings(max_examples=300, deadline=None)
@given(st.text(alphabet=" \t\n\r\vax\u00a0", max_size=60))
def test_tidy_gives_what_the_regex_version_gave(text: str) -> None:
    assert _tidy(text) == _OLD_NEWLINES.sub("\n\n", _OLD_BLANK_RUN.sub("\n", text)).strip()


# --- the deadline (L-13) --------------------------------------------------------------------


def _after(calls: int) -> tuple[Callable[[], bool], list[int]]:
    seen = [0]

    def expired() -> bool:
        seen[0] += 1
        return seen[0] > calls

    return expired, seen


PARAGRAPHS = "".join(f"<p>line {i}</p>" for i in range(4000))


def test_a_spent_deadline_gives_no_text_and_the_l13_note() -> None:
    result = html_to_text(PARAGRAPHS, expired=lambda: True)
    assert (result.text, result.truncated) == ("", True)
    assert result.notes == (NOTE_LIMIT_DEADLINE,)


def test_a_deadline_that_passes_during_the_walk_keeps_the_text_so_far() -> None:
    full = html_to_text(PARAGRAPHS)
    expired, seen = _after(3)
    partial = html_to_text(PARAGRAPHS, expired=expired)
    assert NOTE_LIMIT_DEADLINE in partial.notes and partial.truncated
    assert 0 < len(partial.text) < len(full.text) and full.text.startswith(partial.text)
    assert seen[0] == 4  # asked again every CHECK_INTERVAL nodes, and stopped at the first yes


def test_the_walk_asks_about_the_deadline_periodically() -> None:
    expired, seen = _after(10**9)
    html_to_text(PARAGRAPHS, expired=expired)
    assert seen[0] > 2 + 4000 // CHECK_INTERVAL


def test_a_deadline_before_the_parse_stops_before_the_parse(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def parse(source: str) -> Any:
        raise AssertionError("parsed")

    monkeypatch.setattr(html_module, "_parse", parse)
    assert html_to_text("<p>x</p>", expired=lambda: True).notes == (NOTE_LIMIT_DEADLINE,)


def test_a_deadline_after_the_parse_shows_nothing_even_for_a_small_page() -> None:
    expired, _ = _after(1)
    result = html_to_text(f"<p>{CANARY}</p>", expired=expired)
    assert (result.text, result.truncated, result.notes) == ("", True, (NOTE_LIMIT_DEADLINE,))


def test_a_deadline_between_two_style_elements_shows_nothing() -> None:
    page = f"<style>/* none */</style><p>{CANARY}</p>"  # no symbol, so no look inside the sheet
    expired, _ = _after(2)
    result = html_to_text(page, expired=expired)
    assert result.text == "" and result.notes == (NOTE_LIMIT_DEADLINE,)


def test_a_deadline_during_sheet_collection_shows_nothing() -> None:
    page = f"<style>p{{display:none}}</style><p>{CANARY}</p>"
    expired, _ = _after(2)  # the entry and the post-parse looks pass; the first style stops
    result = html_to_text(page, expired=expired)
    assert result.text == "" and result.truncated
    assert result.notes == (NOTE_LIMIT_DEADLINE,)


def test_a_deadline_inside_a_long_style_sheet_shows_nothing() -> None:
    rules = "".join(f".c{i}{{color:red}}" for i in range(3000))
    page = f"<style>{rules}p{{display:none}}</style><p>{CANARY}</p>"
    expired, seen = _after(3)
    result = html_to_text(page, expired=expired)
    assert result.text == "" and NOTE_LIMIT_DEADLINE in result.notes
    assert seen[0] == 4


def test_a_deadline_that_never_passes_changes_nothing() -> None:
    for page in (PARAGRAPHS, f"<style>.a{{color:red}}</style><p class=a>{CANARY}</p>"):
        assert html_to_text(page, expired=lambda: False) == html_to_text(page)


def test_the_deadline_note_reads_as_l13_in_the_content_vocabulary() -> None:
    note = HTML_NOTES[NOTE_LIMIT_DEADLINE]
    assert (note.kind, note.limit) == ("limit_exceeded", "L-13")


def _html_part() -> PartInfo:
    return PartInfo("2", "text/html", "8bit", None, 1, charset="utf-8", disposition="attachment")


def test_the_extractor_and_the_body_path_both_pass_the_deadline_on() -> None:
    info, data = _html_part(), PARAGRAPHS.encode()
    for expired in (lambda: True, _after(3)[0]):
        notes = Notes()
        rendered = render_part(
            info,
            data,
            partial=False,
            max_chars=10_000,
            limits=html_module.Limits(),
            notes=notes,
            expired=expired,
        )
        assert any(n.limit == "L-13" for n in notes.items) and rendered.truncated


def test_extract_text_passes_the_deadline_to_the_html_extractor_only() -> None:
    result = extract_text(_html_part(), PARAGRAPHS.encode(), expired=lambda: True)
    assert result.text == "" and result.truncated
    assert [(n.kind, n.limit) for n in result.notes] == [("limit_exceeded", "L-13")]
    plain = PartInfo("2", "text/plain", "8bit", None, 1, charset="utf-8", disposition="attachment")
    assert extract_text(plain, b"hello", expired=lambda: True).text == "hello"


def test_an_injected_extractor_keeps_its_three_arguments() -> None:
    seen: list[int] = []

    def custom(part: PartInfo, data: bytes, limits: object) -> Any:
        seen.append(1)
        return extract_text(part, data)

    extract_text(_html_part(), b"<p>x</p>", extractors={"text/html": custom}, expired=lambda: True)
    assert seen == [1]


# --- style sheet selectors ------------------------------------------------------------------


def test_a_long_selector_list_shares_what_its_rule_says() -> None:
    selectors = ",".join(f".a{i}" for i in range(40_000))
    rule = (
        "color:#123;background:#456;font-size:12px;color:#111!important;background:#222!important"
    )
    tracemalloc.start()
    try:
        html_to_text(f"<style>{selectors}{{{rule}}}</style><p class=a5>x</p>")
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 40 * 1024 * 1024


def test_a_shared_rule_is_not_changed_through_one_of_its_selectors() -> None:
    sheet = parse_stylesheet(".a,.b{color:#111}.b{color:#222}")
    assert sheet.style_for("p", ["a"], None).color == (17, 17, 17)
    assert sheet.style_for("p", ["b"], None).color == (34, 34, 34)
    later = parse_stylesheet(".a{color:#333}")
    sheet.update(later)
    assert sheet.style_for("p", ["a"], None).color == (51, 51, 51)
    assert sheet.style_for("p", ["b"], None).color == (34, 34, 34)


def test_rules_of_several_style_elements_apply_in_document_order() -> None:
    page = "<style>p{display:none}</style><style>p{display:block}</style>"
    shown = html_to_text(f"{page}<p>{CANARY}</p>")
    assert CANARY not in shown.text  # display:none always wins, whatever follows
    colours = "<style>.a{color:#fff}</style><style>.a{color:#000}</style>"
    assert CANARY in html_to_text(f'{colours}<p class="a">{CANARY}</p>').text


# --- nested selects -------------------------------------------------------------------------


def _nested_selects(depth: int, tail_bytes: int) -> str:
    chain = "<select><option>" * depth
    return chain + "<b>x</b>" * (tail_bytes // 8)


def test_a_chain_of_nested_selects_is_not_scanned_once_per_level() -> None:
    chain = _nested_selects(119, 1024 * 1024)
    single = _nested_selects(1, 1024 * 1024)
    assert NOTE_HIDDEN in html_to_text(chain).notes
    # One select over the same tail is one scan; a scan per level costs several times that.
    assert_costs_at_most(lambda: html_to_text(chain), lambda: html_to_text(single), 2)


def test_a_select_inside_a_select_is_dropped_and_noted() -> None:
    source = f"<select><option>shown<select><option>{CANARY}</option></select></option></select>"
    result = html_to_text(source)
    assert CANARY not in result.text and NOTE_HIDDEN in result.notes
    assert html_to_text("<select><option>a</option><option>b</option></select>").text == "a"


def test_the_backdrop_cap_is_the_l46_row_and_not_a_config_key() -> None:
    from mailferret import limits

    assert limits.MAX_BACKDROP_COLOURS == 128
    assert "max_backdrop_colours" not in limits.Limits.model_fields


def _chain(depth: int, style: str, siblings: int) -> str:
    inner = f'<p style="{style}">t</p>' * siblings
    return f'<div style="{style}">' * depth + inner + "</div>" * depth


@pytest.mark.parametrize(
    "style",
    [
        "font-size:.999999999em",
        "transform:scale(1.0000001);zoom:.999999999",
        "font-size:1e300em;scale:1.0000001",
        "font-size:1.0000000001e-3em",
        "opacity:.996",
        "filter:opacity(.996)",
        "fill-opacity:.996;opacity:.999",
        "background:rgba(255,255,250,.01)",
        "opacity:.996;background:rgba(255,255,250,.01)",
        "opacity:.996;background:rgba(255,255,250,.01);color:rgba(0,0,0,.9)",
    ],
)
def test_sizes_and_scales_multiplied_down_a_deep_tree_cost_no_more_than_a_shallow_one(
    style: str,
) -> None:
    deep, shallow = _chain(250, style, 2000), _chain(1, style, 2000)
    assert html_to_text(deep).text.count("t") == (0 if "e-3" in style else 2000)
    assert_costs_at_most(lambda: html_to_text(deep), lambda: html_to_text(shallow), 2)


# --- faded groups painting translucent layers, at the depth and layer cap (#310) -----------


def _faded(depth: int, leaves: str, *, styled: bool = True, stops: int = CAP) -> str:
    light = _gradient([f"rgb({128 + i},250,240)" for i in range(stops)])
    top = f'<div style="background:{light}">' if styled else "<div>"
    layer = '<div style="opacity:.995;background:rgba(255,250,255,.01)">' if styled else "<div>"
    return top + layer * depth + leaves + "</div>" * (depth + 1)


def _count_backdrop_work(monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    """Calls to ``Backdrops.under`` and ``faint``, the colours ``under`` builds and the widest
    integer of a layer or fade it sees."""
    work = {"under": 0, "faint": 0, "layers": 0, "most": 0, "bits": 0, "fade": 0}
    real_under, real_faint = css.Backdrops.under, css.Backdrops.faint

    def under(
        self: css.Backdrops, layers: Iterable[tuple[Shade, int] | None], fade: Fraction
    ) -> css.Backdrops:
        result = real_under(self, layers, fade)
        work["under"] += 1
        work["layers"] += len(result.layers)
        work["most"] = max(work["most"], len(result.layers))
        work["fade"] = max(work["fade"], fade.denominator.bit_length())
        for layer in result.layers:
            work["bits"] = max(work["bits"], *(abs(value).bit_length() for value in layer))
        return result

    def faint(self: css.Backdrops, text: Shade, alpha: Fraction | int) -> bool:
        work["faint"] += 1
        return real_faint(self, text, alpha)

    monkeypatch.setattr(css.Backdrops, "under", under)
    monkeypatch.setattr(css.Backdrops, "faint", faint)
    return work


_BITS = 112  # the layer grid (2**96) times 255 * 255 and a margin
_FADE_BITS = 65  # the fade grid, 2**64


def test_text_under_faded_layers_at_the_depth_and_layer_cap_is_judged_with_bounded_work(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    work = _count_backdrop_work(monkeypatch)
    counted = []
    for leaves in (1000, 4000):
        work.update(dict.fromkeys(work, 0))
        assert html_to_text(_faded(250, "<b></b>t" * leaves)).text.count("t") == leaves
        counted.append(dict(work))
    few, many = counted
    assert few == many  # no backdrop work per text node: each element is judged once
    assert many["under"] == 250 and many["most"] <= CAP
    assert many["faint"] <= 2 * 250
    assert many["bits"] <= _BITS and many["fade"] <= _FADE_BITS


def test_text_under_faded_layers_at_the_depth_and_layer_cap_costs_linear_time() -> None:
    assert_scales_linearly(lambda n: html_to_text(_faded(250, "<b></b>t" * n)), 1000, 4000)


def test_layers_painted_under_deep_faded_groups_cost_no_more_than_under_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stops, leaves = CAP // 2, 1000
    work = _count_backdrop_work(monkeypatch)
    per_leaf = []
    for depth in (1, 240):
        work.update(dict.fromkeys(work, 0))
        layered = '<b style="background:rgba(250,255,255,.02)">t</b>' * leaves
        assert html_to_text(_faded(depth, layered, stops=stops)).text.count("t") == leaves
        assert work["under"] == depth + leaves and work["most"] <= stops
        assert work["bits"] <= _BITS and work["fade"] <= _FADE_BITS
        per_leaf.append(work["layers"] - depth * stops)
    assert per_leaf == [leaves * stops] * 2


def _translucent_chain(depth: int, leaves: int) -> str:
    light = _gradient([f"rgb({128 + i},250,240)" for i in range(CAP // 2)])
    layers = "".join(
        f'<div style="background:rgba(255,255,{i % 9 + 1}0,.01)">' for i in range(depth)
    )
    leaf = '<b style="background:rgba(250,255,255,.02)">t</b>'
    return f'<div style="background:{light}">' + layers + leaf * leaves + "</div>" * (depth + 1)


def test_translucent_backgrounds_blended_down_a_deep_tree_keep_their_integers_small(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    work = {"blend": 0, "bits": 0}
    real_blend = css.blend

    def blend(top: tuple[int, ...], base: Shade) -> Shade:
        result = real_blend(top, base)
        work["blend"] += 1
        work["bits"] = max(work["bits"], *(Fraction(c).denominator.bit_length() for c in result))
        return result

    monkeypatch.setattr(css, "blend", blend)
    monkeypatch.setattr(html_module, "blend", blend)
    depth, leaves = 240, 200
    assert html_to_text(_translucent_chain(depth, leaves)).text.count("t") == leaves
    assert work["blend"] >= (depth + leaves) * (CAP // 2)  # every colour of every layer
    assert work["bits"] <= _FADE_BITS
