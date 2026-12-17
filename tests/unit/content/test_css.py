from __future__ import annotations

import itertools
import math
import tracemalloc
from fractions import Fraction

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from mailferret.content import css as css_module
from mailferret.content.css import (
    ALL_NAMES,
    CANVAS_TEXT,
    CURRENT,
    INHERITED,
    MEDIUM,
    ONE,
    SYSTEM_PREFIX,
    UNKNOWN,
    WHITE,
    Backdrop,
    Color,
    ColorValue,
    Fade,
    Flag,
    FontSize,
    Props,
    Scope,
    Shade,
    Sized,
    Style,
    Zoom,
    admits_dark,
    admits_only_dark,
    backdrops,
    blend,
    compose,
    custom_name_sets,
    custom_properties,
    evaluate,
    faint,
    font_size,
    legacy_color,
    over,
    override,
    painted,
    parse_declarations,
    parse_stylesheet,
    preprocess,
    selects_dark,
    settle,
    sized,
    svg_transform,
    too_small,
)
from mailferret.content.html import NOTE_HIDDEN, html_to_text
from mailferret.limits import (
    MAX_VAR_CUSTOM_PROPERTIES,
    MAX_VAR_SCAN_CHARS,
    MAX_VAR_VALUE_CHARS,
)
from tests.unit.content.timing import assert_scales_linearly

CR, LF, FF, NUL, REPLACEMENT = chr(13), chr(10), chr(12), chr(0), chr(0xFFFD)
BACKSLASH = chr(92)
CANARY = "MAILFERRET-CANARY"

# `\75` is "u"; the escape swallows exactly one whitespace character after it.
URL_NAME_VARIANTS = {
    "cr": BACKSLASH + "75" + CR + "rl",
    "lf": BACKSLASH + "75" + LF + "rl",
    "ff": BACKSLASH + "75" + FF + "rl",
    "crlf": BACKSLASH + "75" + CR + LF + "rl",
    "space": BACKSLASH + "75 rl",
    "none": BACKSLASH + "75rl",
    "padded": BACKSLASH + "000075" + CR + "rl",
}


def _hides(css: str) -> bool:
    return parse_stylesheet(css).style_for("b", ["h"], None).hidden


def test_preprocess_normalises_newlines_and_nul() -> None:
    assert preprocess(f"a{CR}{LF}b{CR}c{FF}d{NUL}e") == f"a{LF}b{LF}c{LF}d{REPLACEMENT}e"
    assert preprocess("plain") == "plain"


@pytest.mark.parametrize("variant", sorted(URL_NAME_VARIANTS))
def test_escaped_url_name_followed_by_any_newline_keeps_the_scan_in_sync(variant: str) -> None:
    name = URL_NAME_VARIANTS[variant]
    css = f'.h{{background:{name}(a"b);display:none;x:{name}(c"d)}}'
    assert _hides(css), variant


def test_escape_swallows_only_one_whitespace_after_preprocessing() -> None:
    css = f'.h{{background:{BACKSLASH}75{CR}{LF}rl(a"b);display:none;x:y}}'
    assert _hides(css)


@pytest.mark.parametrize(
    "css",
    [
        f".h{{display:{CR}none}}",
        f".h{{display{CR}:{FF}none{CR}}}",
        f".h{{x:y;{CR}display:none}}",
        f".h{{display:none{CR}!{FF}important}}",
        f".h{{{BACKSLASH}64{CR}isplay:none}}",
        f".h{{{BACKSLASH}64{FF}isplay:none}}",
        f".h{{{BACKSLASH}64{CR}{LF}isplay:none}}",
    ],
)
def test_cr_and_ff_separated_declarations(css: str) -> None:
    assert _hides(css)


def test_escape_in_a_function_name_fails_closed_inline() -> None:
    for name in URL_NAME_VARIANTS.values():
        _, unsafe = parse_declarations(f"background:{name}(x.png)")
        assert unsafe, name
    assert parse_declarations(f"color:r{BACKSLASH}67b(1,2,3)")[1]
    for safe in ("background:url(x.png)", "color:rgb(1,2,3)", f"{BACKSLASH}63olor:red", "a:b"):
        assert not parse_declarations(safe)[1], safe


def test_escape_in_a_function_name_hides_the_element_with_a_note() -> None:
    name = URL_NAME_VARIANTS["cr"]
    result = html_to_text(f"<p>a</p><span style='background:{name}(x.png)'>{CANARY}</span>")
    assert result.text == "a"
    assert NOTE_HIDDEN in result.notes


def test_cr_separated_inline_display_none() -> None:
    declarations, unsafe = parse_declarations(f"color:red;{CR}display{FF}:{CR}none")
    assert not unsafe
    assert declarations == [("color", "red", False), ("display", "none", False)]
    assert evaluate(declarations).hidden


def test_preprocessing_and_name_scan_are_linear() -> None:
    builders = [
        lambda n: (BACKSLASH + "75" + CR) * n,
        lambda n: "a" * (5 * n),
        lambda n: BACKSLASH + "75" * (2 * n),
        lambda n: (BACKSLASH + "75rl(") * (3 * n // 4),
    ]

    def scan(n: int) -> None:
        for build in builders:
            css = build(n)
            parse_declarations(css)
            parse_stylesheet(f"x{{{css}}}")

    assert_scales_linearly(scan, 50_000, 200_000)


def _tiny(css: str) -> Flag | None:
    return evaluate(parse_declarations(css)[0]).tiny


@pytest.mark.parametrize(
    ("css", "expected"),
    [
        ("font-size:0", Flag.ON),
        ("font-size:1px", Flag.ON),
        ("font-size:1pt", Flag.ON),
        ("font-size:0.3mm", Flag.ON),
        ("font-size:0em", Flag.ON),
        ("font-size:12px", Flag.OFF),
        ("font-size:1in", Flag.OFF),
        ("font-size:xx-large", Flag.OFF),
        ("font-size:initial", Flag.OFF),
        ("font:italic bold 12px/1.5 a", Flag.INHERIT),
        ("font:small a", Flag.INHERIT),
        ("font:0/0 a", Flag.ON),
        ("font-size:1em", Flag.INHERIT),
        ("font-size:100%", Flag.INHERIT),
        ("font-size:12", Flag.INHERIT),
        ("font-size:larger", Flag.INHERIT),
        ("font-size:calc(1px+1em)", Flag.ON),
        ("font-size:var(--s)", Flag.ON),
        ("font:1em a", Flag.INHERIT),
        ("font:inherit", Flag.INHERIT),
        ("font:initial", Flag.INHERIT),
        ("font:12px", Flag.INHERIT),
        ("font:large", Flag.INHERIT),
        ("font:bogus 12px a", Flag.INHERIT),
        ("font:initial a", Flag.INHERIT),
        ("font:12px/1.5", Flag.INHERIT),
        ("font:12px / 1.5 a", Flag.INHERIT),
        ("font:bogus 0 a", Flag.ON),
        ("font:0", Flag.ON),
        ("font-size:12.px", Flag.INHERIT),
        ("font-size:", None),
        ("color:red", None),
    ],
)
def test_font_size_allowlist(css: str, expected: Flag | None) -> None:
    assert _tiny(css) is expected


def test_an_unrecognised_value_never_clears_a_hiding_one() -> None:
    assert override(Flag.ON, Flag.INHERIT) is Flag.ON
    assert override(Flag.ON, Flag.OFF) is Flag.OFF
    assert override(Flag.OFF, Flag.INHERIT) is Flag.INHERIT
    assert override(Flag.ON, None) is Flag.ON
    assert _tiny("font-size:0;font-size:bogus") is Flag.ON
    assert _tiny("font-size:12px;font-size:1em") is Flag.INHERIT
    assert _tiny("font-size:0 !important;font-size:12px") is Flag.ON


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("hidden", Flag.ON),
        ("collapse", Flag.ON),
        ("visible", Flag.OFF),
        ("initial", Flag.OFF),
        ("inherit", Flag.INHERIT),
        ("unset", Flag.INHERIT),
        ("revert", Flag.INHERIT),
        ("bogus", Flag.INHERIT),
    ],
)
def test_visibility_allowlist(value: str, expected: Flag) -> None:
    assert evaluate(parse_declarations(f"visibility:{value}")[0]).invisible is expected


@pytest.mark.parametrize(
    ("css", "expected"),
    [
        ("background:linear-gradient(#fff,#fff)", (255, 255, 255)),
        (
            "background-image:linear-gradient(white 0%,#ffffff 50%,rgb(255,255,255))",
            (255, 255, 255),
        ),
        ("background:radial-gradient(circle at 50% 50%,#000,#000)", (0, 0, 0)),
        ("background:linear-gradient(#fff,#000)", frozenset({(255, 255, 255), (0, 0, 0)})),
        ("background:linear-gradient(#fff,transparent)", Backdrop(frozenset({WHITE}), clear=True)),
        ("background:linear-gradient(#fff,blue)", frozenset({(255, 255, 255), (0, 0, 255)})),
        ("background:linear-gradient(#fff,#fff),url(x.png)", (255, 255, 255)),
        (
            "background:linear-gradient(#000,#fff),url(x.png)",
            frozenset({(0, 0, 0), (255, 255, 255)}),
        ),
        ("background:url(x.png)", (255, 255, 255)),
        ("background-image:url(x.png)", (255, 255, 255)),
        ("background-image:linear-gradient(#000,#111)", frozenset({(0, 0, 0), (17, 17, 17)})),
        ("background-color:#fff;background-image:url(x.png)", (255, 255, 255)),
        ("background-image:url(x.png);background-color:#fff", (255, 255, 255)),
        (
            "background-color:#fff;background-image:linear-gradient(#000,#000)",
            frozenset({(255, 255, 255), (0, 0, 0)}),
        ),
        ("background:#fff;background-image:none", (255, 255, 255)),
        (
            "background-color:rgba(0,0,0,.5);background-image:url(x.png)",
            Backdrop(frozenset({WHITE}), frozenset({(0, 0, 0, 128)})),
        ),
        (
            "background-color:rgba(0,0,0,.5);background-image:linear-gradient(#000,#fff)",
            Backdrop(frozenset({(0, 0, 0), WHITE}), frozenset({(0, 0, 0, 128)})),
        ),
        (
            "background:linear-gradient(#000,#111),url(x.png)",
            frozenset({(0, 0, 0), (17, 17, 17)}),
        ),
        ("background:linear-gradient(transparent,#000),url(x.png)", frozenset({(0, 0, 0), WHITE})),
        (
            "background:linear-gradient(#000,#111),url(x.png) #fff",
            frozenset({(0, 0, 0), (17, 17, 17), WHITE}),
        ),
        ("background:url(x.png) #000", (0, 0, 0)),
        (
            "background:url(a.png), linear-gradient(#000,#111) #000",
            frozenset({(0, 0, 0), (17, 17, 17), WHITE}),
        ),
        (
            "background:url(a.png), url(b.png), linear-gradient(#000,#111)",
            frozenset({(0, 0, 0), (17, 17, 17), WHITE}),
        ),
        ("background:linear-gradient(#000,#111), url(b.png)", frozenset({(0, 0, 0), (17, 17, 17)})),
        (
            "background:linear-gradient(transparent,#000), url(b.png) #fff",
            frozenset({(0, 0, 0), WHITE}),
        ),
        ("background:url(a.png), url(b.png)", WHITE),
        ("background:linear-gradient(rgba(0,0,0,.5),rgba(0,0,0,.5)),url(x.png)", (127, 127, 127)),
        ("background:linear-gradient(rgba(0,0,0,.5),rgba(0,0,0,.5)) #000", (0, 0, 0)),
        ("background:#000 url(x.png)", (0, 0, 0)),
        ("background-color:#fff;background-color:transparent", "transparent"),
        ("background-color:#fff;background-color:initial", "transparent"),
        ("background-color:#fff;background-color:unset", "transparent"),
        ("background:#fff;background:url(x.png)", (255, 255, 255)),
        ("background:#fff;background:none", "transparent"),
        ("background-image:none", None),
        (
            "background-image:url(a.png), linear-gradient(#000,#111)",
            frozenset({(0, 0, 0), (17, 17, 17), WHITE}),
        ),
        ("background-image:url(a.png), foo(1)", UNKNOWN),
        ("background-image:-webkit-gradient(linear,0 0,0 100%,from(#000),to(#000))", UNKNOWN),
        ("background:-webkit-gradient(linear,0 0,0 100%,from(#000),to(#000))", UNKNOWN),
        ("background-image:image(#000)", UNKNOWN),
        ("background-image:element(#x)", UNKNOWN),
        ("background-image:paint(x)", UNKNOWN),
        ("background-image:cross-fade(url(a.png), url(b.png), 50%)", UNKNOWN),
        ("background-image:image-set(url(a.png) 1x)", UNKNOWN),
        ("background:image-set(url(a.png) 1x) #fff", UNKNOWN),
        ("background-image:-webkit-linear-gradient(top, #fff, #fff)", (255, 255, 255)),
        ("background-image:repeating-radial-gradient(#fff, #fff 10px)", (255, 255, 255)),
        ("background-color:rgba(0,0,0,.5)", (0, 0, 0, 128)),
        (
            "background-image:linear-gradient(rgba(0,0,0,.5),#000)",
            Backdrop(frozenset({(0, 0, 0)}), frozenset({(0, 0, 0, 128)})),
        ),
        ("background-image:linear-gradient(oklch(0 0 0),#000)", UNKNOWN),
        ("background:url(x.png) #123456", (0x12, 0x34, 0x56)),
        (
            "background:linear-gradient(#000,#111) #fff",
            frozenset({(0, 0, 0), (17, 17, 17), (255, 255, 255)}),
        ),
        ("background:transparent", "transparent"),
    ],
)
def test_backdrop_of_gradients_and_fallbacks(css: str, expected: ColorValue) -> None:
    assert evaluate(parse_declarations(css)[0]).background == expected


def test_exponents_parse_and_em_is_not_an_exponent() -> None:
    assert _tiny("font-size:1e1px") is Flag.OFF
    assert _tiny("font-size:1e-9px") is Flag.ON
    assert _tiny("font-size:1em") is Flag.INHERIT
    assert _tiny("font-size:1ex") is Flag.INHERIT
    assert _tiny("font-size:1e1em") is Flag.INHERIT


@pytest.mark.parametrize(
    ("css", "expected"),
    [
        ("font-size:calc(0px)", Flag.ON),
        ("font-size:min(0px,12px)", Flag.ON),
        ("font-size:min(0px,var(--x))", Flag.ON),
        ("font-size:clamp(0px,0px,0px)", Flag.ON),
        ("font-size:clamp(0px,var(--x),0px)", Flag.ON),
        ("font-size:calc(0.5em * 0)", Flag.ON),
        ("font-size:calc(12px)", Flag.INHERIT),
        ("font-size:max(12px,0px)", Flag.INHERIT),
        ("font-size:max(0px,var(--x))", Flag.ON),
        ("font-size:calc(1em + 0px)", Flag.ON),
        ("font-size:calc(0.01em + 0px)", Flag.ON),
        ("font-size:min(1em, 2em)", Flag.ON),
        ("font-size:calc(100% - 1px)", Flag.ON),
        ("font-size:calc(0px", Flag.ON),
        ("font-size:calc(0px) bogus", Flag.ON),
        ("font-size:calc(0px 1px)", Flag.ON),
        ("font-size:calc(1px / 0)", Flag.ON),
    ],
)
def test_constant_math_functions(css: str, expected: Flag) -> None:
    flag = _tiny(css)
    assert flag is expected


def test_nested_math_is_bounded_and_fails_closed() -> None:
    assert _tiny("font-size:" + "calc(" * 200_000 + "12px" + ")" * 200_000) is Flag.ON
    assert _tiny("font-size:calc(" + "1px + " * 200_000 + "1px)") is Flag.INHERIT

    def evaluate_math(n: int) -> None:
        _tiny("font-size:" + "calc(" * n + "12px" + ")" * n)
        _tiny("font-size:calc(" + "1px + " * n + "1px)")

    assert_scales_linearly(evaluate_math, 50_000, 200_000)


def test_opacity_and_offsets_accept_exponents_and_math() -> None:
    for css in (
        "opacity:0e0",
        "opacity:1e-9",
        "opacity:calc(0)",
        "left:-1e9px",
        "left:calc(-9999px)",
        "left:1e9px",
    ):
        assert evaluate(parse_declarations(css)[0]).hidden, css
    for css in ("opacity:1", "opacity:1e-1", "opacity:calc(1)", "left:-1e2px", "left:1e2px"):
        assert not evaluate(parse_declarations(css)[0]).hidden, css


UNIMPLEMENTED = [
    "round(0.4px,1px)",
    "abs(0px)",
    "sign(0)",
    "sin(0)",
    "cos(1)",
    "mod(5px,2px)",
    "rem(5px,2px)",
    "pow(2,3)",
    "hypot(3px,4px)",
    "log(1)",
    "exp(0)",
    "atan2(1,1)",
    "attr(x)",
    "foo(1)",
    "-webkit-foo(1)",
    "calc(round(1px,1px))",
]


@pytest.mark.parametrize("function", UNIMPLEMENTED)
def test_unimplemented_functions_fail_closed_in_every_hiding_property(function: str) -> None:
    assert _tiny(f"font-size:{function}") is Flag.ON
    assert _tiny(f"font:{function} a") is Flag.ON
    assert evaluate(parse_declarations(f"visibility:{function}")[0]).invisible is Flag.ON
    for css in (f"opacity:{function}", f"left:{function}", f"text-indent:{function}"):
        assert evaluate(parse_declarations(css)[0]).hidden, css
    boxed = evaluate(parse_declarations(f"overflow:hidden;max-height:{function}")[0])
    assert boxed.hidden


@pytest.mark.parametrize(
    ("css", "expected"),
    [
        ("font-size:-webkit-calc(0px)", Flag.ON),
        ("font-size:-moz-calc(0px)", Flag.ON),
        ("font-size:-webkit-calc(12px)", Flag.INHERIT),
        ("font-size:calc(0px / 0)", Flag.ON),
        ("font-size:calc(0 / 0)", Flag.ON),
        ("font-size:calc(1px / 0)", Flag.ON),
        ("font-size:calc(-1px / 0)", Flag.ON),
        ("font-size:calc(0px * nan)", Flag.ON),
        ("font-size:calc(nan * 1px)", Flag.ON),
        ("font-size:calc(infinity * 1px)", Flag.ON),
        ("font-size:calc(-infinity * 1px)", Flag.ON),
        ("font-size:calc(infinity * 0px)", Flag.ON),
        ("font-size:min(nan * 1px, 20px)", Flag.ON),
        ("font-size:min(20px, nan * 1px)", Flag.ON),
        ("font-size:max(20px, nan * 1px)", Flag.ON),
        ("font-size:clamp(20px, 30px, nan * 1px)", Flag.ON),
        ("font-size:max(1px, nan * 1px, 20px)", Flag.ON),
        ("font-size:min(20px, 30px, nan * 1px)", Flag.ON),
        ("font-size:clamp(20px, nan * 1px, 30px)", Flag.ON),
        ("font-size:clamp(nan * 1px, 20px, 30px)", Flag.ON),
        ("font-size:calc(pi * 0px)", Flag.ON),
        ("font-size:calc(pi * 1px)", Flag.INHERIT),
        ("font-size:calc(e * 1px)", Flag.INHERIT),
        ("font-size:calc(1e999px)", Flag.ON),
        ("font:calc(0px) a", Flag.ON),
        ("font:calc(12px) a", Flag.INHERIT),
        ("font:calc(12px/2) a", Flag.INHERIT),
        ("font:calc(0px)/1 a", Flag.ON),
        ("font:12px/calc(0px) a", Flag.INHERIT),
        ("font:clamp(7px,2vw,18px) a", Flag.ON),
    ],
)
def test_degenerate_results_prefixes_and_shorthand_math(css: str, expected: Flag) -> None:
    assert _tiny(css) is expected


@pytest.mark.parametrize(
    "css",
    [
        "opacity:calc(0/0)",
        "opacity:calc(nan)",
        "opacity:calc(0%)",
        "opacity:min(0%,1)",
        "opacity:calc(0.2%)",
        "opacity:min(1, 0.2%)",
        "opacity:calc(1/0)",
        "left:calc(-infinity * 1px)",
        "left:calc(nan * 1px)",
        "left:calc(1px / 0)",
        "left:-webkit-calc(-9999px)",
    ],
)
def test_degenerate_opacity_and_offset_values_hide(css: str) -> None:
    assert evaluate(parse_declarations(css)[0]).hidden


@pytest.mark.parametrize(
    "css",
    ["opacity:calc(0.5)", "opacity:calc(50%)", "opacity:min(50%,1)"],
)
def test_ordinary_math_does_not_hide(css: str) -> None:
    assert not evaluate(parse_declarations(css)[0]).hidden


@pytest.mark.parametrize(
    "css",
    [
        "left:min(nan * 1px, 5px)",
        "left:max(5px, nan * 1px)",
        "left:clamp(0px, nan * 1px, 5px)",
        "left:min(5px, nan * 1px)",
        "left:max(1px, nan * 1px)",
        "left:max(1px, nan * 1px, 2px)",
        "left:min(1px, 2px, nan * 1px)",
        "left:clamp(0px, 1px, nan * 1px)",
        "left:clamp(nan * 1px, 1px, 5px)",
        "opacity:min(1, nan)",
        "opacity:max(1, nan)",
        "opacity:clamp(0, 1, nan)",
        "opacity:clamp(nan, 1, 1)",
        "left:calc(1px * 1e308 * 10)",
        "left:calc(-1px * 1e308 * 10)",
        "left:calc(1px * 1e308 * 10 - 1px * 1e308 * 10)",
        "opacity:min(nan, 1)",
        "opacity:max(nan, 0.5)",
        "opacity:clamp(0, nan, 1)",
        "opacity:calc(1e308 * 10)",
        "opacity:calc(infinity)",
        "opacity:calc(-infinity)",
        "opacity:calc(0.1 + 0.2 - 0.3)",
        "opacity:calc(1 - 0.9 - 0.1)",
    ],
)
def test_non_finite_and_inexact_math_hides_offsets_and_opacity(css: str) -> None:
    assert evaluate(parse_declarations(css)[0]).hidden


def test_inexact_opacity_math_that_stays_visible_does_not_hide() -> None:
    assert not evaluate(parse_declarations("opacity:calc(0.1 + 0.2 - 0.3 + 0.5)")[0]).hidden


@pytest.mark.parametrize(
    "value",
    [
        "calc(0.001 * (1em / 1em))",
        "clamp(0, 1em / 1px, 1)",
        "min(1, 1em / 1px)",
        "max(0.001, 1vw / 1vw)",
        "calc(0.5 * 1em)",
    ],
)
@pytest.mark.parametrize("name", ["opacity", "fill-opacity"])
def test_opacity_math_not_evaluated_hides_and_fades_to_nothing(name: str, value: str) -> None:
    style = evaluate(parse_declarations(f"{name}:{value}")[0])
    assert style.hidden
    assert (style.fade.fill if name == "fill-opacity" else style.fade.opacity) == 0
    assert not evaluate(parse_declarations(f"{name}:calc(0.5 * 1)")[0]).hidden


@pytest.mark.parametrize(
    ("css", "expected"),
    [
        ("font-size:calc(1px * 1e308 * 10)", Flag.ON),
        ("font-size:calc(1px * 1e308 * 10 - 1px * 1e308 * 10)", Flag.ON),
        ("font-size:calc(0.1px + 0.2px - 0.3px)", Flag.ON),
        ("font-size:calc(0.3px - 0.1px - 0.2px)", Flag.ON),
        ("font-size:calc(12px + 0.1px + 0.2px - 0.3px)", Flag.INHERIT),
    ],
)
def test_non_finite_and_inexact_font_size_math(css: str, expected: Flag) -> None:
    assert _tiny(css) is expected


def test_non_finite_results_fail_closed_even_where_they_are_not_small() -> None:
    # Without the finite check NaN compares false and +inf is not tiny: both would show the text.
    assert _tiny("font-size:calc(0px / 0)") is Flag.ON
    assert _tiny("font-size:calc(infinity * 1px)") is Flag.ON
    assert evaluate(parse_declarations("left:calc(1px / 0)")[0]).hidden
    assert evaluate(parse_declarations("opacity:calc(nan)")[0]).hidden


def test_an_upper_bound_is_never_used_as_an_exact_operand() -> None:
    # min() with an unknown only bounds the value from above: later arithmetic must not treat
    # the bound as the value. What cannot be evaluated is then tiny, never readable.
    assert _tiny("font-size:calc(min(0px, 1%) * -1)") is Flag.ON
    assert _tiny("font-size:calc(1px - min(0px, 1%))") is Flag.ON
    assert _tiny("font-size:calc(1em + 2px)") is Flag.ON
    assert _tiny("font-size:calc(1em * 0 + 12px)") is Flag.INHERIT
    assert _tiny("font-size:clamp(14px, 2vw, 18px)") is Flag.INHERIT
    assert _tiny("font-size:clamp(7px, 2vw, 18px)") is Flag.ON
    assert _tiny("font-size:min(20px, 1em)") is Flag.INHERIT


@pytest.mark.parametrize(
    ("css", "expected"),
    [
        ("font-size:min(100px,.1vw)", Flag.ON),
        ("font-size:min(100px,5vw)", Flag.ON),
        ("font-size:min(1em,100px,.1vw)", Flag.ON),
        ("font-size:min(100px,.1cqw)", Flag.ON),
        ("font-size:min(100px,1lh)", Flag.ON),
        ("font-size:min(100px,1cap)", Flag.ON),
        ("font-size:min(100px,1foo)", Flag.ON),
        ("font-size:clamp(.1vw,4vw,32px)", Flag.ON),
        ("font-size:calc(14px - 1vw)", Flag.ON),
        ("font-size:calc(-1 * max(14px,1vw))", Flag.ON),
        ("font-size:calc(14px - max(14px,1vw))", Flag.ON),
        ("font-size:calc(max(14px,1vw) * 0.01)", Flag.ON),
        ("font-size:min(max(14px,1vw),.1vw)", Flag.ON),
        ("font-size:max(1px,1vw)", Flag.ON),
        ("font-size:max(14,1vw)", Flag.ON),
        ("font-size:clamp(14,1vw,20)", Flag.ON),
        ("font-size:max(14px*1px,1vw)", Flag.ON),
        ("font-size:max(14px,1foo)", Flag.ON),
        ("font-size:max(14px,foo)", Flag.ON),
        ("font-size:min(100px,foo)", Flag.ON),
        ("font-size:max(14px,0foo)", Flag.ON),
        ("font-size:max(14px,0deg)", Flag.ON),
        ("font-size:calc(14px + 0deg)", Flag.ON),
        ("font-size:max(14px,0vw)", Flag.INHERIT),
        ("font-size:min(1e999px,50ex)", Flag.ON),
        ("font-size:clamp(1px,50ex,1e999px)", Flag.ON),
        ("font-size:max(14px,1deg)", Flag.ON),
        ("font-size:calc(14px * 1px * 0)", Flag.ON),
        ("font-size:calc(14px * 1.2)", Flag.INHERIT),
        ("font-size:calc(1.2 * 14px)", Flag.INHERIT),
        ("font-size:calc(14px / 2)", Flag.INHERIT),
        ("font-size:calc(2 * (7px + 1px))", Flag.INHERIT),
        ("font-size:min(14px, 50%)", Flag.INHERIT),
        ("font-size:clamp(12px, 1.5 * 10px, 20px)", Flag.INHERIT),
        ("font-size:max(1e999px,1vw)", Flag.ON),
        ("font-size:max(calc(infinity * 1px),1vw)", Flag.ON),
        ("font-size:max(14px,1vw,calc(nan * 1px))", Flag.ON),
        ("font-size:max(14px,1vw*nan)", Flag.ON),
        ("font-size:max(14px,0*(1vw*infinity))", Flag.ON),
        ("font-size:max(14px,1vw*infinity)", Flag.ON),
        ("font-size:max(14px,1vw)", Flag.ON),
        ("font-size:max(1vw,14px)", Flag.ON),
        ("font-size:max(1vw,1cqw,14px,.1vw)", Flag.ON),
        ("font-size:clamp(16px,4vw,32px)", Flag.INHERIT),
        ("font-size:clamp(14px,2vw,18px)", Flag.INHERIT),
        ("font-size:clamp(7px,2vw,18px)", Flag.ON),
        ("font-size:clamp(14px,1.5vw + 8px,20px)", Flag.INHERIT),
        ("font-size:clamp(16px,2vw + 1rem,32px)", Flag.INHERIT),
        ("font-size:clamp(14px,calc(1vw + 8px),20px)", Flag.INHERIT),
        ("font-size:clamp(16px,calc(16px + 8 * ((100vw - 320px) / 880)),24px)", Flag.INHERIT),
        ("font-size:clamp(12pt,2vw,18pt)", Flag.INHERIT),
        ("font-size:clamp(0.5in,2vw,2in)", Flag.INHERIT),
        ("font-size:clamp(16px,1vw * 2,32px)", Flag.INHERIT),
        ("font-size:clamp(14px,2vw + 1%,20px)", Flag.INHERIT),
        ("font-size:clamp(16px,-1vw + 20px,32px)", Flag.INHERIT),
        ("font-size:clamp(16px,calc(2vw + 1ex),24px)", Flag.INHERIT),
        ("font-size:clamp(16px,2vw + 1foo,20px)", Flag.ON),
        ("font-size:clamp(16px,calc(nan*1vw),24px)", Flag.ON),
        ("font-size:clamp(16px,calc(1vw*nan),24px)", Flag.ON),
        ("font-size:clamp(16px,1vw*NaN,24px)", Flag.ON),
        ("font-size:clamp(16px,calc(0/0*1vw),24px)", Flag.ON),
        ("font-size:clamp(16px,calc(nan*1px + 1vw),24px)", Flag.ON),
        ("font-size:clamp(16px,calc(infinity*1vw - infinity*1vw),24px)", Flag.ON),
        ("font-size:clamp(16px,calc(1vw/0 - 1vw/0),24px)", Flag.ON),
        ("font-size:min(24px,calc(nan*1vw))", Flag.ON),
        ("font-size:clamp(16px,1vw*1e300*1e300*0,24px)", Flag.ON),
        ("font-size:clamp(16px,calc(1vw*1e300*1e300*0 + 20px),24px)", Flag.ON),
        ("font-size:clamp(16px,calc(1vw*1e300*1e300 - 1vw*1e300*1e300),24px)", Flag.ON),
        ("font-size:clamp(16px,calc(1vw/1e-300/1e-300*0),24px)", Flag.ON),
        ("font-size:clamp(16px,calc(1e999vw*0 + 20px),24px)", Flag.ON),
        ("font-size:clamp(16px,calc((1vw + 1e308px)*2*0 + 20px),24px)", Flag.ON),
        ("font-size:clamp(16px,calc((1vw + 1e308px + 1e308px)*0 + 20px),24px)", Flag.ON),
        ("font-size:clamp(16px,calc((1e308px + 1vw)*10*0 + 20px),24px)", Flag.ON),
        ("font-size:clamp(16px,calc(((1vw + 1e300px)*1e9)*0 + 20px),24px)", Flag.ON),
        ("font-size:clamp(16px,calc((1vw + 1e308px + 1e308px)*0),24px)", Flag.ON),
        (
            "font-size:clamp(16px,calc(1vw + 1e308px + 1e308px - (1vw + 1e308px + 1e308px)),24px)",
            Flag.ON,
        ),
        ("font-size:clamp(16px,calc((1vw - 1e308px - 1e308px)*0 + 20px),24px)", Flag.ON),
        ("font-size:clamp(16px,calc(max(1vw, 1e308px)*10*0),24px)", Flag.ON),
        ("font-size:clamp(16px,calc(1vw*1e40*0),24px)", Flag.ON),
        ("font-size:clamp(16px,calc(1e99vw*0),24px)", Flag.ON),
        ("font-size:clamp(16px,calc(1vw*1e20*1e20*0),24px)", Flag.ON),
        ("font-size:clamp(16px,calc(1vw*1e20*1e5*0 + 20px),24px)", Flag.INHERIT),
        ("font-size:clamp(16px,calc(min(1vw,-infinity*1px)*0),24px)", Flag.ON),
        ("font-size:clamp(16px,calc(min(1vw,-infinity*1px) + infinity*1px),24px)", Flag.ON),
        ("font-size:clamp(16px,calc(min(1vw,-infinity*1px)*0 + 20px),24px)", Flag.ON),
        ("font-size:clamp(16px,calc(0*min(1vw,-infinity*1px) + 20px),24px)", Flag.ON),
        ("font-size:clamp(-infinity*1px,1vw,-infinity*1px)", Flag.ON),
        ("font-size:calc(min(1vw,-infinity*1px)*0 + 20px)", Flag.ON),
        ("font-size:max(14px,calc(0*min(1vw,-infinity*1px) + 20px))", Flag.ON),
        ("font-size:min(24px,calc(max(1vw,infinity*1px)*0))", Flag.ON),
        ("font-size:clamp(16px,calc(max(1vw,infinity*1px)*0 + 20px),24px)", Flag.ON),
        ("font-size:clamp(16px,calc(max(1vw,infinity*1px) - max(1vw,infinity*1px)),24px)", Flag.ON),
        ("font-size:clamp(16px,2vw*foo,20px)", Flag.ON),
        ("font-size:clamp(16px,foo*2vw,20px)", Flag.ON),
        ("font-size:clamp(16px,2vw/foo,20px)", Flag.ON),
        ("font-size:calc(nan*1ex)", Flag.ON),
        ("font-size:clamp(16px,2deg,20px)", Flag.ON),
        ("font-size:clamp(16px,foo,20px)", Flag.ON),
        ("font-size:clamp(16px,1vw*1px,24px)", Flag.ON),
        ("font-size:clamp(16px,calc(1vw*1px),24px)", Flag.ON),
        ("font-size:clamp(16px,1px/1vw,24px)", Flag.ON),
        ("font-size:clamp(16px,1vw/1px,24px)", Flag.ON),
        ("font-size:clamp(16px,2vw + 1,24px)", Flag.ON),
        ("font-size:clamp(16px,2vw,24)", Flag.ON),
        ("font-size:clamp( 16px , 4vw , 32px )", Flag.INHERIT),
        ("font-size:clamp(5pt,2vw,18pt)", Flag.ON),
        ("font-size:clamp(2mm,2vw,18px)", Flag.ON),
        ("font-size:clamp(0.083in,2vw,18px)", Flag.ON),
        ("font-size:clamp(7.99px,calc(1vw + 8px),20px)", Flag.ON),
        ("font-size:clamp(+14px,2vw,18px)", Flag.ON),
        ("font-size:clamp(14e0px,2vw,18px)", Flag.ON),
        ("font-size:clamp(\uff11\uff14px,2vw,18px)", Flag.ON),
        ("font-size:clamp(1000000px,2vw,20px)", Flag.ON),
        ("font-size:clamp(14px,2vw,18px", Flag.ON),
        ("font-size:clamp(14px,2vw,18px)+0px", Flag.ON),
        ("font-size:-moz-clamp(14px,2vw,18px)", Flag.ON),
        ("font-size:min(clamp(14px,2vw,18px),30px)", Flag.ON),
        ("font-size:clamp(14px,2vw,infinity * 1px)", Flag.ON),
        ("font-size:clamp(14px,2vw,1.5em)", Flag.ON),
        ("font-size:clamp(14px,2vw,20foo)", Flag.ON),
        ("font-size:clamp(14px,1.5vw+8px,20px)", Flag.ON),
        ("font-size:-webkit-clamp(14px,2vw,18px)", Flag.ON),
        ("font-size:calc(clamp(14px,2vw,18px))", Flag.ON),
        ("font-size:clamp(14px,2vw,18px,20px)", Flag.ON),
        ("font-size:clamp(1rem,4vw,2rem)", Flag.ON),
        ("font-size:min(max(14px,1vw),100px)", Flag.ON),
        ("font-size:calc(max(14px,1vw))", Flag.ON),
        ("font-size:min(100px,40px)", Flag.INHERIT),
    ],
)
def test_math_that_reads_an_unresolved_unit_hides_and_a_known_one_keeps(
    css: str, expected: Flag
) -> None:
    assert _tiny(css) is expected


def test_math_over_many_arguments_stays_linear() -> None:
    assert _tiny("font-size:max(" + "1vw," * 1000 + "14px)") is Flag.ON
    assert _tiny("font-size:min(" + "14px," * 1000 + "1vw)") is Flag.ON

    def evaluate_math(n: int) -> None:
        _tiny("font-size:max(" + "1vw," * n + "14px)")
        _tiny("font-size:min(" + "14px," * n + "1vw)")
        _tiny("font-size:" + "max(1vw," * n + "14px" + ")" * n)

    assert_scales_linearly(evaluate_math, 20_000, 80_000)


@pytest.mark.parametrize(
    ("value", "parent", "expected"),
    [
        ("min(100px, .1vw)", (Fraction(16), None), (None, Fraction(0))),
        ("min(1em, 100px, .1vw)", (Fraction(16), None), (None, Fraction(0))),
        ("min(100px, 1ex)", (Fraction(16), None), (None, Fraction(0))),
        ("min(100px, 1lh)", (Fraction(16), None), (None, Fraction(0))),
        ("max(14px, 1vw)", (Fraction(16), None), (None, Fraction(0))),
        ("max(2px, .001vw)", (Fraction(16), None), (None, Fraction(0))),
        ("clamp(2px, .001vw, 100px)", (Fraction(16), None), (None, Fraction(0))),
        ("max(14px, 1vw)", (None, Fraction(1, 2)), (None, Fraction(0))),
        ("max(1em, 1vw)", (Fraction(16), ONE), (None, Fraction(0))),
        ("max(1em, 1vw)", (None, Fraction(1, 20)), (None, Fraction(0))),
    ],
)
def test_a_math_size_with_an_unresolved_unit_is_read_as_shrunk_to_nothing(
    value: str, parent: Sized, expected: Sized
) -> None:
    assert sized(font_size(value), parent, MEDIUM) == expected


def test_a_size_not_known_judges_the_known_pixels_beside_the_shrink() -> None:
    kept = font_size("1cqw")
    assert kept is not None
    under = sized(kept, (Fraction(2), ONE), MEDIUM)
    assert under == (None, Fraction(1, 8)) and not too_small(under, ONE)
    assert too_small(sized(FontSize(factor=Fraction(1, 2)), under, MEDIUM), ONE)
    assert sized(kept, (Fraction(2), Fraction(1, 2)), MEDIUM) == (None, Fraction(1, 8))
    assert sized(kept, (Fraction(40), Fraction(1, 2)), MEDIUM) == (None, Fraction(1, 2))


def test_a_size_not_known_never_credits_an_enlargement_above_it() -> None:
    kept = font_size("1vw")
    assert kept is not None
    assert sized(kept, (None, Fraction(10)), MEDIUM) == (None, ONE)
    assert sized(kept, (Fraction(160), Fraction(3)), MEDIUM) == (None, ONE)
    assert sized(kept, (None, Fraction(1, 2)), MEDIUM) == (None, Fraction(1, 2))


def test_a_size_not_known_keeps_the_shrink_above_it() -> None:
    third = FontSize(factor=Fraction(3, 10))
    kept = font_size("1cqw")
    assert kept is not None
    shrunk = sized(third, sized(third, MEDIUM, MEDIUM), MEDIUM)
    under = sized(kept, shrunk, MEDIUM)
    assert under == (None, Fraction(9, 100)) and too_small(under, ONE)
    assert too_small(sized(third, under, MEDIUM), ONE)
    assert sized(kept, (None, Fraction(1, 2)), MEDIUM) == (None, Fraction(1, 2))
    assert sized(kept, MEDIUM, MEDIUM) == (None, ONE)  # an ordinary size is not a shrink
    assert sized(kept, (Fraction(32), None), MEDIUM) == (None, ONE)
    assert sized(kept, (None, ONE), MEDIUM) == (None, ONE)
    assert sized(font_size("12px"), shrunk, MEDIUM) == (12, None)  # only an absolute length resets


def _style(css: str) -> Style:
    return evaluate(parse_declarations(css)[0])


# Any variable read in a hiding property hides, wherever it sits and whatever it falls back to.
VARIABLE_READS = [
    "var(--x)",
    "var(--x, 13px)",
    "var(--x, var(--y, 13px))",
    "VAR(--X)",
    "v\\61r(--x)",
    "env(x)",
    "env(x, 13px)",
    "env(safe-area-inset-left)",
    "calc(var(--x) + 1px)",
    "calc(20px + env(x))",
    "min(20px, var(--x))",
    "max(20px, var(--x, 20px))",
    "clamp(14px, var(--x), 18px)",
]
HIDING_DECLARATIONS = [
    "font-size:{v}",
    "font:{v} a",
    "font:12px/{v} a",
    "font:italic bold 12px a, {v}",
    "visibility:{v}",
    "opacity:{v}",
    "display:{v}",
    "mso-hide:{v}",
    "clip-path:{v}",
    "left:{v}",
    "margin-left:{v}",
    "margin:{v} auto",
    "inset:{v}",
    "translate:{v}",
    "transform:{v}",
    "scale:{v}",
    "clip:{v}",
    "content-visibility:{v}",
    "text-indent:{v}",
    "overflow:{v};height:0",
    "overflow:hidden;height:{v}",
    "overflow:hidden;max-width:{v}",
]


@pytest.mark.parametrize("read", VARIABLE_READS)
@pytest.mark.parametrize("declaration", HIDING_DECLARATIONS)
def test_any_variable_read_in_a_hiding_property_hides(declaration: str, read: str) -> None:
    style = _style("--x:13px;" + declaration.replace("{v}", read))
    hidden_by = [
        style.hidden,
        style.tiny is Flag.ON,
        style.invisible is Flag.ON,
    ]
    assert any(hidden_by), declaration


@pytest.mark.parametrize(
    "css",
    [
        "color:var(--x)",
        "background:var(--x)",
        "background-color:var(--x, #fff)",
        "padding:var(--x)",
        "border-color:var(--x)",
        "line-height:var(--x)",
        "font-family:var(--x)",
        "font-weight:var(--x)",
        "padding-left:env(safe-area-inset-left)",
        "--x:0px;color:red",
        "--font-size:0;color:red",
    ],
)
def test_variables_in_other_properties_stay_harmless(css: str) -> None:
    style = _style(css)
    assert not style.hidden
    assert style.tiny is None
    assert style.invisible is None


def test_clipping_and_a_zero_box_from_different_rules_hide() -> None:
    sheet = parse_stylesheet(".a{overflow:hidden} .b{height:0}")
    assert sheet.style_for("b", ["a", "b"], None).hidden
    assert not sheet.style_for("b", ["a"], None).hidden
    assert not sheet.style_for("b", ["b"], None).hidden


def test_rules_apply_in_source_order_not_class_attribute_order() -> None:
    sheet = parse_stylesheet(".v{font-size:14px}.h{font-size:0}")
    assert sheet.style_for("b", ["h", "v"], None).tiny is Flag.ON
    assert sheet.style_for("b", ["v", "h"], None).tiny is Flag.ON
    sheet = parse_stylesheet(".h{font-size:0}.v{font-size:14px}")
    assert sheet.style_for("b", ["h", "v"], None).tiny is Flag.OFF
    assert sheet.style_for("b", ["v", "h"], None).tiny is Flag.OFF


def test_specificity_importance_and_style_elements() -> None:
    sheet = parse_stylesheet(".h{font-size:0}b{font-size:14px}")
    assert sheet.style_for("b", ["h"], None).tiny is Flag.ON
    sheet = parse_stylesheet("#i{font-size:14px}.h{font-size:0}b.h{font-size:0}")
    assert sheet.style_for("b", ["h"], "i").tiny is Flag.OFF
    sheet = parse_stylesheet(".h{font-size:0 !important}.v{font-size:14px}")
    assert sheet.style_for("b", ["v", "h"], None).tiny is Flag.ON
    first = parse_stylesheet(".v{font-size:14px}")
    later = parse_stylesheet(".h{font-size:0}")
    first.update(later)
    assert first.style_for("b", ["h", "v"], None).tiny is Flag.ON
    assert first.style_for("b", ["v"], None).tiny is Flag.OFF
    reverse = parse_stylesheet(".h{font-size:0}")
    reverse.update(parse_stylesheet(".v{font-size:14px}"))
    assert reverse.style_for("b", ["h", "v"], None).tiny is Flag.OFF


def test_a_key_with_many_rules_stays_cheap_and_keeps_the_last_effect() -> None:
    def work(n: int) -> None:
        sheet = parse_stylesheet(".g{font-size:14px}" + ".f{color:red}" * n + ".f{font-size:0}")
        for _ in range(n // 2):
            assert sheet.style_for("b", ["g", "f"], None).tiny is Flag.ON

    assert_scales_linearly(work, 12_500, 50_000)


def test_selectors_are_stored_only_in_one_of_the_supported_forms() -> None:
    sheet = parse_stylesheet("span#x{font-size:0}#x{font-size:14px}")
    assert sheet.style_for("span", [], "x").tiny is Flag.ON
    assert sheet.style_for("div", [], "x").tiny is Flag.OFF
    sheet = parse_stylesheet("#x{font-size:14px}span#x{font-size:0}")
    assert sheet.style_for("span", [], "x").tiny is Flag.ON
    assert sheet.style_for("div", [], "x").tiny is Flag.OFF
    mixed = parse_stylesheet(".a, .b.a{font-size:0}")
    assert mixed.style_for("b", ["a"], None).tiny is Flag.ON
    assert mixed.style_for("b", ["b"], None).tiny is None
    for selector in (".a.b", "div .x", ".a#x", "span.a.b", "a[href]", "b:hover", "*", ".a > .b"):
        ignored = parse_stylesheet(f"{selector}{{font-size:0}}")
        for tag, classes, ident in (("b", ["a", "b", "x"], "x"), ("div", ["x"], None)):
            assert ignored.style_for(tag, classes, ident).tiny is None, selector


LONG_TOKENS = {
    "url_opens": "background:" + "url(" * 50_000,
    "url_escapes": "background:url(" + (BACKSLASH + "a") * 50_000,
    "double_quote": 'content:"' + "a" * 200_000,
    "single_quote": "content:'" + "a" * 200_000,
    "ident": "a" * 200_000 + ":b",
    "escaped_ident": (BACKSLASH + "61") * 50_000 + ":b",
}


@pytest.mark.parametrize("name", sorted(LONG_TOKENS))
def test_a_long_token_needs_no_regex_stack(name: str) -> None:
    css = f".a{{{LONG_TOKENS[name]}}}"
    tracemalloc.start()
    try:
        parse_stylesheet(css)
        parse_declarations(LONG_TOKENS[name])
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 16 * len(css), (len(css), peak)


def _text_color(value: str) -> ColorValue:
    return evaluate(parse_declarations(f"color:{value}")[0]).color


def _backdrop(value: str, name: str = "background") -> ColorValue:
    return evaluate(parse_declarations(f"{name}:{value}")[0]).background


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("#fff", (255, 255, 255)),
        ("#FFFF", (255, 255, 255)),
        ("#ffffff00", "transparent"),
        ("#fff0", "transparent"),
        ("rgb(300,300,300)", (255, 255, 255)),
        ("rgb(-5 0 0)", (0, 0, 0)),
        ("rgb(50%,50%,50%)", (128, 128, 128)),
        ("rgb(127.5 0 0)", (128, 0, 0)),
        ("rgb(1e2 0 0)", (100, 0, 0)),
        ("rgb(none 0 0)", (0, 0, 0)),
        ("rgba(0,0,0,0.001)", "transparent"),
        ("rgb(0 0 0 / 0.1%)", "transparent"),
        ("rgb(0 0 0 / 0.5)", (0, 0, 0, 128)),
        ("hsl(0,0%,100%)", (255, 255, 255)),
        ("hsl(0 0% 100% / 0)", "transparent"),
        ("hsl(120deg 100% 50%)", (0, 255, 0)),
        ("hsl(0.5turn 100% 50%)", (0, 255, 255)),
        ("hsl(200grad 100% 50%)", (0, 255, 255)),
        ("hsl(3.14159265rad 100% 50%)", (0, 255, 255)),
        ("hsl(480 100% 50%)", (0, 255, 0)),
        ("hsl(-240 100% 50%)", (0, 255, 0)),
        ("hsl(0 -50% 50%)", (128, 128, 128)),
        ("hsl(0 100% 150%)", (255, 255, 255)),
        ("hsla(240,100%,50%,1)", (0, 0, 255)),
        ("hwb(0 100% 0%)", (255, 255, 255)),
        ("hwb(0 0% 100%)", (0, 0, 0)),
        ("hwb(120 0% 0%)", (0, 255, 0)),
        ("hwb(0 50% 50%)", (128, 128, 128)),
        ("hwb(0 0% 0% / 0)", "transparent"),
        ("rgb(0 0 0 / 0.99)", (0, 0, 0)),
        ("rgb(0 0 0 / 0.98)", (0, 0, 0, 250)),
        ("rgba(0,0,0,0.5)", (0, 0, 0, 128)),
        ("#00000080", (0, 0, 0, 128)),
        ("#000f", (0, 0, 0)),
        ("hsla(0,0%,100%,0.5)", (255, 255, 255, 128)),
        ("rgb(0% 0% 0%)", (0, 0, 0)),
        ("rgb(none 0 0)", (0, 0, 0)),
        ("hsl(none none none)", (0, 0, 0)),
        ("windowtext", SYSTEM_PREFIX + "windowtext"),
        ("canvastext", CANVAS_TEXT),
        ("buttontext", SYSTEM_PREFIX + "buttontext"),
        ("window", SYSTEM_PREFIX + "window"),
        ("canvas", SYSTEM_PREFIX + "canvas"),
        ("linktext", SYSTEM_PREFIX + "linktext"),
        ("-webkit-link", SYSTEM_PREFIX + "-webkit-link"),
        ("navy", (0, 0, 128)),
        ("rebeccapurple", (102, 51, 153)),
        ("transparent", "transparent"),
    ],
)
def test_color_values(value: str, expected: ColorValue) -> None:
    assert _text_color(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        "oklch(1 0 0)",
        "oklab(1 0 0)",
        "lab(100 0 0)",
        "lch(100 0 0)",
        "color(srgb 1 1 1)",
        "color-mix(in srgb, white, black)",
        "light-dark(#fff, #000)",
        "rgb(from white r g b)",
        "hsl(from white h s l)",
        "highlight",
        "buttonface",
        "graytext",
        "accentcolor",
        "-webkit-focus-ring-color",
        "hsl(0 100 50)",
        "hsl(0, 0, 0)",
        "hsl(0 0% 0 / 1)",
        "hwb(0, 0%, 0%)",
        "hwb(0 0 0)",
        "rgb(none, 0, 0)",
        "rgb(0, none, 0)",
        "rgb(1, 2, 50%)",
        "rgb(1 2 50%)",
        "rgb(1e308% 0 0)",
        "rgb(-1e308% 0 0)",
        "rgb(1e999 0 0)",
        "rgb(0 0 0 / 1e999)",
        "hsl(1e999 0% 0%)",
        "hsl(1e999deg 0% 0%)",
        "hsl(0 0% 0% / 1e999%)",
        "notacolor",
        "#ff",
        "#fffff",
        "#fffffff",
        "#ggg",
        "rgb(1 2)",
        "rgb(1 2 3 4)",
        "rgb(1,2,3 / 0.5)",
        "rgb(1 2 3 /)",
        "rgb(,1,2,3)",
        "rgb(1,2,3,)",
        "rgb(calc(255) 0 0)",
        "rgb(1px 2 3)",
        "rgb(var(--r) 0 0)",
        "hsl(0 0% 0% / 1 / 2)",
        "hsl(1foo 0% 0%)",
        "hsl(1e999 0% 0%)",
        "hwb(0 0%)",
        "var(--x)",
        "env(x)",
        "fff",
        "red blue",
    ],
)
def test_an_unevaluated_color_is_unknown_never_undeclared(value: str) -> None:
    assert _text_color(value) == UNKNOWN
    assert _backdrop(value, "background-color") == UNKNOWN


@pytest.mark.parametrize(
    ("value", "text", "backdrop"),
    [
        ("inherit", INHERITED, INHERITED),
        ("unset", INHERITED, "transparent"),
        ("initial", CANVAS_TEXT, "transparent"),
        ("revert", UNKNOWN, "transparent"),
        ("revert-layer", UNKNOWN, UNKNOWN),
    ],
)
def test_css_wide_keywords_are_declared_values(
    value: str, text: ColorValue, backdrop: ColorValue
) -> None:
    assert _text_color(value) == text
    assert _backdrop(value, "background-color") == backdrop
    assert _backdrop(value) == backdrop


def test_currentcolor_is_the_inherited_text_colour_and_camouflage_for_a_backdrop() -> None:
    assert _text_color("currentcolor") == INHERITED
    assert _backdrop("currentcolor") == CURRENT
    assert _backdrop("currentcolor", "background-color") == CURRENT


@pytest.mark.parametrize(
    "value",
    [
        "#000 initial",
        "initial #000",
        "url(x.png) inherit",
        "inherit, #000",
        "none, unset",
        "revert-layer",
        "initial, revert-layer",
    ],
)
def test_a_wide_keyword_beside_anything_in_a_background_is_unknown(value: str) -> None:
    assert _backdrop(value) == UNKNOWN


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("initial", None),
        ("unset", None),
        ("inherit", UNKNOWN),
        ("revert", None),
        ("none, initial", UNKNOWN),
    ],
)
def test_a_background_image_keyword_is_known_only_as_the_whole_value(
    value: str, expected: ColorValue
) -> None:
    assert _backdrop(value, "background-image") == expected


def test_a_keyword_that_comes_from_a_fallback_is_not_a_css_wide_keyword() -> None:
    for name in ("color", "background", "background-color", "-webkit-text-fill-color"):
        for word in ("initial", "inherit", "unset"):
            found = evaluate(parse_declarations(f"{name}:var(--x, {word})")[0], Scope.root())
            assert UNKNOWN in (found.color, found.background, found.text_fill), (name, word)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("#fff url(x.png) no-repeat", (255, 255, 255)),
        ("#000 url(x.png) no-repeat center / cover", (0, 0, 0)),
        ("url(x.png) 0 0 / 100% auto repeat-x #123456", (0x12, 0x34, 0x56)),
        ("url(a.png), url(b.png) #000", (0, 0, 0)),
        ("url( 'a b.png' ) fixed border-box padding-box #000", (0, 0, 0)),
        ("calc(1px + 2px) 50% #000", (0, 0, 0)),
        ("canvas", (255, 255, 255)),
        ("url(a.png) #fff, url(b.png)", UNKNOWN),
        ("#fff, url(b.png) #000", UNKNOWN),
        ("#fff #000", UNKNOWN),
        ("#fff text", UNKNOWN),
        ("linear-gradient(#fff, #fff) text", UNKNOWN),
        ("url(a.png), url(b.png) repeat-x #000", (0, 0, 0)),
        ("none #000", (0, 0, 0)),
        ("none", "transparent"),
        ("initial", "transparent"),
        ("inherit", INHERITED),
        ("url(x.png)", (255, 255, 255)),
        ("transparent", "transparent"),
        ("oklch(0 0 0)", UNKNOWN),
        ("#000 oklch(0 0 0)", UNKNOWN),
        ("#000 foo", UNKNOWN),
        ("#000 foo(1)", UNKNOWN),
        ("url(x.png) var(--c)", UNKNOWN),
        ("var(--b, #000)", UNKNOWN),
        ("linear-gradient(oklch(1 0 0), #fff)", UNKNOWN),
        ("linear-gradient(var(--a), #fff)", UNKNOWN),
        ("linear-gradient(currentcolor, #fff)", UNKNOWN),
        ("linear-gradient(to right, #fff, #fff)", (255, 255, 255)),
        ("-webkit-linear-gradient(top, #fff, #fff)", (255, 255, 255)),
        ("linear-gradient(45deg, #fff 0%, #fff 100%)", (255, 255, 255)),
        ("linear-gradient(#fff, transparent)", Backdrop(frozenset({WHITE}), clear=True)),
    ],
)
def test_background_shorthand_tokens(value: str, expected: ColorValue) -> None:
    assert _backdrop(value) == expected


def test_a_variable_in_a_colour_property_is_unknown() -> None:
    assert evaluate(parse_declarations("--w:#fff;color:var(--w)")[0]).color == UNKNOWN
    assert evaluate(parse_declarations("background:var(--b)")[0]).background == UNKNOWN
    assert evaluate(parse_declarations("background-color:env(x, #000)")[0]).background == UNKNOWN


def test_an_unknown_colour_replaces_an_earlier_known_one() -> None:
    assert _text_color("#000;color:oklch(1 0 0)") == UNKNOWN
    assert _text_color("oklch(1 0 0);color:#000") == (0, 0, 0)


def test_the_named_colour_table_is_complete() -> None:
    table = css_module._NAMED_COLORS
    assert len(table) == 148
    assert all(len(rgb) == 3 and all(0 <= c <= 255 for c in rgb) for rgb in table.values())
    gray = [name for name in table if "gray" in name]
    assert len(gray) == 7
    for name in gray:
        assert table[name] == table[name.replace("gray", "grey")]
    assert table["aqua"] == table["cyan"]
    assert table["fuchsia"] == table["magenta"]
    for name, rgb in {
        "black": (0, 0, 0),
        "white": (255, 255, 255),
        "red": (255, 0, 0),
        "lime": (0, 255, 0),
        "blue": (0, 0, 255),
        "green": (0, 128, 0),
        "gray": (128, 128, 128),
        "silver": (192, 192, 192),
        "orange": (255, 165, 0),
        "rebeccapurple": (102, 51, 153),
        "yellowgreen": (154, 205, 50),
    }.items():
        assert table[name] == rgb


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("ffffff", (255, 255, 255)),
        ("#FFF", (255, 255, 255)),
        ("  #ffffff  ", (255, 255, 255)),
        ("NAVY", (0, 0, 128)),
        ("chucknorris", (192, 0, 0)),
        ("#abc", (170, 187, 204)),
        ("#abcd", (0xAB, 0xCD, 0x00)),
        ("abcdef", (0xAB, 0xCD, 0xEF)),
        ("f", (15, 0, 0)),
        ("#12345678", (0x12, 0x45, 0x78)),
        ("zzz", (0, 0, 0)),
        ("rgb(255,255,255)", (0, 80, 37)),
        ("a\U0001f600", (10, 0, 0)),
        ("transparent", None),
        ("TRANSPARENT", None),
        ("", None),
        (" \t ", None),
    ],
)
def test_legacy_attribute_colours(value: str, expected: ColorValue) -> None:
    assert legacy_color(value) == expected


def _direct(css: str) -> bool:
    return evaluate(parse_declarations(css)[0]).direct


OFFSET_PROPERTIES = [
    "left",
    "right",
    "top",
    "bottom",
    "text-indent",
    "margin",
    "margin-left",
    "margin-right",
    "margin-top",
    "margin-bottom",
    "margin-inline-start",
    "margin-block-end",
    "inset",
    "inset-inline-start",
    "inset-block-end",
    "translate",
]


VERTICAL_MARGINS = [
    "margin-top",
    "margin-bottom",
    "margin-block",
    "margin-block-start",
    "margin-block-end",
]
SIDE_MARGINS = ["margin", "margin-left", "margin-right", "margin-inline-start"]
TIGHT_PROPERTIES = [
    n for n in OFFSET_PROPERTIES if n not in VERTICAL_MARGINS + SIDE_MARGINS and n != "translate"
]


@pytest.mark.parametrize("name", OFFSET_PROPERTIES)
@pytest.mark.parametrize("unit", ["px", "pt", "pc", "in", "cm", "mm", "q", "em", "rem"])
@pytest.mark.parametrize("sign", ["-", ""])
def test_a_far_absolute_offset_hides_on_every_side_in_either_direction(
    name: str, unit: str, sign: str
) -> None:
    for magnitude in ("1e4", "1e9", "1e308") if sign == "" else ("1e3", "5000", "1e9", "1e308"):
        assert _direct(f"{name}:{sign}{magnitude}{unit}"), (name, unit, sign, magnitude)
    assert _direct(f"{name}:{sign}1e-9px 1e9{unit}") or sign == "-"


@pytest.mark.parametrize("name", VERTICAL_MARGINS)
@pytest.mark.parametrize(
    ("value", "hides"),
    [
        ("150px", False),
        ("1000px", False),
        ("2000px", False),
        ("2001px", True),
        ("1600pt", True),
        ("1400pt", False),
        ("21in", True),
        ("100em", False),
        ("100rem", False),
        ("101em", True),
        ("100%", False),
        ("101%", True),
        ("-100px", False),
        ("-101px", True),
        ("-6.25em", False),
        ("-6.5em", True),
        ("-1%", True),
        ("2000px 2001px", True),
    ],
)
def test_a_vertical_margin_is_kept_up_to_a_generous_cap(name: str, value: str, hides: bool) -> None:
    assert _direct(f"{name}:{value}") is hides


@pytest.mark.parametrize("name", TIGHT_PROPERTIES)
@pytest.mark.parametrize(
    ("value", "hides"),
    [
        ("100px", False),
        ("101px", True),
        ("150px", True),
        ("2000px", True),
        ("6.25em", False),
        ("7em", True),
        ("-100px", False),
        ("-101px", True),
        ("50%", False),
        ("51%", True),
        ("100%", True),
        ("-1%", True),
        ("0vw", False),
        ("1vw", True),
        ("100vw", True),
        ("50vh", True),
        ("12.5ex", False),
        ("12.6ex", True),
        ("12ch", False),
        ("13ch", True),
        ("1lh", False),
        ("6lh", True),
        ("0.8ex", False),
        ("-12.6ex", True),
        ("1foo", True),
    ],
)
def test_an_inset_indent_or_side_margin_keeps_the_tight_bounds(
    name: str, value: str, hides: bool
) -> None:
    assert _direct(f"{name}:{value}") is hides


@pytest.mark.parametrize("name", SIDE_MARGINS)
@pytest.mark.parametrize(
    ("value", "hides"),
    [
        ("108pt", False),  # Word indents a nested quote by 36 pt a level
        ("216pt", False),
        ("450pt", False),
        ("451pt", True),
        ("600px", False),
        ("601px", True),
        ("40em", False),
        ("41em", True),
        ("75ex", False),
        ("76ex", True),
        ("50%", False),
        ("51%", True),
        ("-100px", False),
        ("-101px", True),
        ("-6.25em", False),
        ("-1%", True),
        ("1vw", True),
        ("0vw", False),
        ("calc(10px)", True),
    ],
)
def test_a_side_margin_reaches_far_enough_for_nested_indents(
    name: str, value: str, hides: bool
) -> None:
    assert _direct(f"{name}:{value}") is hides


@pytest.mark.parametrize("name", VERTICAL_MARGINS)
@pytest.mark.parametrize(
    ("value", "hides"),
    [
        ("100vw", False),
        ("101vw", True),
        ("100vh", False),
        ("100ch", False),
        ("200ch", False),
        ("201ch", True),
        ("-1vw", True),
    ],
)
def test_a_vertical_margin_may_use_viewport_units_up_to_a_hundred(
    name: str, value: str, hides: bool
) -> None:
    assert _direct(f"{name}:{value}") is hides


@pytest.mark.parametrize(
    ("value", "hides"),
    [
        ("150px", False),  # one value applies to every side
        ("601px", True),
        ("150px 10px", False),
        ("10px 150px", False),
        ("10px 601px", True),
        ("150px 10px 150px", False),
        ("10px 10px 10px 150px", False),
        ("10px 10px 10px 601px", True),
        ("150px 10px 150px 10px", False),
        ("0 0 0 0.8ex", False),
        ("0 0 0 13ch", False),
        ("0 0 0 76ch", True),
        ("150px 10px 150px 150px", False),
        ("150px 601px 150px 10px", True),
        ("2001px 10px", True),
        ("0 100vw", True),
        ("100vw 0", False),
        ("0 auto", False),
        ("1em 5%", False),
        ("1em 51%", True),
    ],
)
def test_a_margin_shorthand_is_generous_only_for_its_vertical_values(
    value: str, hides: bool
) -> None:
    assert _direct(f"margin:{value}") is hides


@pytest.mark.parametrize(
    ("css", "hides"),
    [
        ("translate:-50%", False),
        ("translate:50% -50%", False),
        ("translate:-51%", True),
        ("translate:51%", True),
        ("translate:-50vw", True),
        ("translate:0vw", False),
        ("translate:100px", False),
        ("translate:101px", True),
        ("translate:-100px", False),
        ("translate:6.25em 0", False),
        ("translate:7em", True),
        ("transform:translate(-50%)", False),
        ("transform:translate(-50%, -50%)", False),
        ("transform:translate(-51%)", True),
        ("transform:translate(51%)", True),
        ("transform:translateX(-50vw)", True),
        ("transform:translateY(0vh)", False),
        ("transform:translate(100px)", False),
        ("transform:translate(101px)", True),
        ("transform:translate(0, 101px)", True),
        ("transform:translate(0, 100px)", False),
        ("transform:translateX(100px)", False),
        ("transform:translateX(101px)", True),
        ("transform:translate(6.25em)", False),
        ("transform:translate(6.26em)", True),
        ("transform:translate(1px, 2px, 3px)", True),
        ("transform:translate()", True),
        ("transform:translate3d(0, 0, 0)", False),
        ("transform:translateZ(0)", False),
        ("transform:translateZ(0px)", False),
        ("transform:translateZ(1px)", True),
        ("transform:translateZ(0) translate(10px)", True),
        ("transform:translateZ()", True),
        ("transform:rotate(5deg, 10px, 10px)", False),
        ("transform:rotate(5deg, 10000px, 0px)", True),
        ("transform:rotate(5deg, 10px)", True),
        ("transform:rotate(5px, 10px, 10px)", True),
        ("transform:translate3d(10px, 0, 0px)", False),
        ("transform:translate3d(0, 0, 1px)", True),
        ("transform:translate3d(0, 101px, 0)", True),
        ("transform:translate3d(0, 0)", True),
        ("transform:translate3d(0, 0, 0) translate(0)", True),
    ],
)
def test_translate_and_its_function_agree(css: str, hides: bool) -> None:
    assert _direct(css) is hides


@pytest.mark.parametrize("name", OFFSET_PROPERTIES)
@pytest.mark.parametrize("sign", ["-", ""])
def test_a_near_absolute_offset_is_kept(name: str, sign: str) -> None:
    for value in ("0", "0px", "1px", "10px", "20pt", "5em", "0.5rem", "1in", "2cm"):
        assert not _direct(f"{name}:{sign}{value}"), (name, sign, value)
    assert not _direct(f"{name}:auto")
    assert not _direct(f"{name}:0 auto")


@pytest.mark.parametrize("name", OFFSET_PROPERTIES)
@pytest.mark.parametrize(
    "value",
    [
        "calc(0px)",
        "calc(1px - 99px)",
        "calc(50% - 10px)",
        "calc(-9999px)",
        "min(-5000px, 1px)",
        "max(1px, 2px)",
        "clamp(1px, 2px, 3px)",
        "-webkit-calc(1px)",
        "var(--x)",
        "env(x)",
        "1px bogus",
        "bogus",
        "0px calc(1px)",
    ],
)
def test_an_offset_that_is_not_a_plain_length_hides(name: str, value: str) -> None:
    assert _direct(f"{name}:{value}"), (name, value)


@pytest.mark.parametrize(
    ("css", "hides"),
    [
        ("mso-hide:screen", True),
        ("mso-hide:all", True),
        ("mso-hide:bogus", True),
        ("mso-hide:none", False),
        ("clip:auto", False),
        ("clip:initial", False),
        ("clip:rect(0,0,0,0)", True),
        ("clip:rect(auto,auto,auto,auto)", True),
        ("clip:bogus", True),
        ("clip-path:none", False),
        ("clip-path:unset", False),
        ("clip-path:inset(0)", True),
        ("clip-path:circle(50%)", True),
        ("clip-path:url(#c)", True),
        ("clip-path:margin-box", True),
        ("-webkit-clip-path:inset(0)", True),
        ("mask:none", False),
        ("mask:linear-gradient(transparent, transparent)", True),
        ("mask-image:linear-gradient(transparent, transparent)", True),
        ("-webkit-mask:url(m.png)", True),
        ("-webkit-mask-image:url(m.png)", True),
        ("mask-image:none", False),
        ("mask-type:alpha", True),
        ("mask:var(--m)", True),
        ("content-visibility:hidden", True),
        ("content-visibility:bogus", True),
        ("content-visibility:visible", False),
        ("content-visibility:auto", False),
        ("contain:none", False),
        ("contain:layout style", False),
        ("contain:strict", True),
        ("contain:size", True),
        ("contain:paint", True),
        ("contain:content", True),
        ("contain:bogus", True),
        ("zoom:normal", False),
        ("zoom:1", False),
        ("zoom:150%", False),
        ("zoom:0.01", True),
        ("zoom:1%", True),
        ("zoom:0", True),
        ("zoom:5", True),
        ("zoom:var(--z)", True),
        ("transform:none", False),
        ("transform:inherit", False),
        ("transform:rotate(90deg)", False),
        ("transform:rotate(0)", False),
        ("transform:rotateZ(1turn)", False),
        ("transform:rotate(1px)", True),
        ("transform:rotate(45)", True),
        ("transform:scale(1.5) translateX(10px)", False),
        ("transform:translate(-50%, -50%)", False),
        ("transform:translate(10px, 20px) rotate(3deg) scale(0.5, 2)", False),
        ("transform:scale(0.5)", False),
        ("transform:scale(2)", False),
        ("transform:scale(0.49)", True),
        ("transform:scale(2.01)", True),
        ("transform:scale(-1)", False),
        ("transform:scale(50%)", False),
        ("transform:scaleX(0)", True),
        ("transform:scale(1px)", True),
        ("transform:scale(calc(1))", True),
        ("transform:scale(.2) scale(.2)", True),
        ("transform:scale(.5) scale(.5)", True),
        ("transform:translateX(-600px) translateX(-600px)", True),
        ("transform:translateX(-100px)", False),
        ("transform:translateX(-101px)", True),
        ("transform:translateX(-100%)", True),
        ("transform:translate(0, calc(-100% - 1000px))", True),
        ("transform:translateZ(-9999px)", True),
        ("transform:scale3d(1, 1, 1)", True),
        ("transform:rotateX(90deg)", True),
        ("transform:rotateY(90deg)", True),
        ("transform:rotate3d(1, 0, 0, 90deg)", True),
        ("transform:skewX(90deg)", True),
        ("transform:skew(10deg)", True),
        ("transform:perspective(1px) translateZ(-1000px)", True),
        ("transform:perspective(10px)", True),
        ("transform:matrix(1,0,0,1,0,0)", True),
        ("transform:matrix3d(1,0,0,0,0,1,0,0,0,0,1,0,0,0,0,100)", True),
        ("transform:made-up(1)", True),
        ("transform:scale(var(--s))", True),
        ("transform:garbage", True),
        ("-webkit-transform:scale(0)", True),
        ("-ms-transform:translateX(-9999px)", True),
        ("-moz-opacity:0", True),
        ("dis-o-play:none", False),
        ("x-webkit-transform:scale(0)", False),
        ("-webkit-font-size:0", False),
        ("scale:none", False),
        ("scale:0.5 2", False),
        ("scale:0.5 0.5 0.5", True),
        ("scale:1 0", True),
        ("scale:0", True),
        ("rotate:none", False),
        ("rotate:45deg", False),
        ("rotate:z 45deg", False),
        ("rotate:y 90deg", True),
        ("rotate:1 0 0 90deg", True),
        ("rotate:x 90deg", True),
    ],
)
def test_clipping_transforms_and_their_allowlists(css: str, hides: bool) -> None:
    assert _direct(css) is hides


@pytest.mark.parametrize(
    ("css", "empty"),
    [
        ("height:0", True),
        ("height:0%", True),
        ("height:5%", False),
        ("height:1px", True),
        ("height:1pt", True),
        ("height:1.5px", False),
        ("height:0.05em", True),
        ("height:0.1em", False),
        ("height:calc(1px)", True),
        ("height:calc(2px)", True),
        ("height:calc(100% - 20px)", False),
        ("height:calc(50% - 100px)", True),
        ("height:calc(100% - 6.25em)", False),
        ("height:calc(100% - 7em)", True),
        ("height:calc(100% - 0px)", False),
        ("height:calc(49% - 20px)", True),
        ("height:calc(100% - 101px)", True),
        ("height:calc(100% + 20px)", True),
        ("height:calc(100% - 20px - 5px)", True),
        ("height:calc(100% - -20px)", True),
        ("height:calc(100% - 1e999px)", True),
        ("height:min(100%, 20px)", True),
        ("height:var(--h)", True),
        ("height:bogus", True),
        ("height:auto", False),
        ("height:fit-content", False),
        ("height:50%", False),
        ("height:2vh", False),
        ("height:-1px", True),
        ("height:2px", False),
        ("height:1e999px", True),
        ("block-size:0", True),
        ("max-inline-size:0.5px", True),
        ("width:auto", False),
    ],
)
def test_a_box_under_one_point_is_empty(css: str, empty: bool) -> None:
    assert evaluate(parse_declarations(css)[0]).empty is empty


@pytest.mark.parametrize(
    ("value", "clips"),
    [
        ("hidden", True),
        ("clip", True),
        ("scroll", True),
        ("auto", True),
        ("overlay", True),
        ("inherit", True),
        ("bogus", True),
        ("visible hidden", True),
        ("visible", False),
        ("initial", False),
        ("unset", False),
    ],
)
def test_only_a_visible_overflow_does_not_clip(value: str, clips: bool) -> None:
    assert evaluate(parse_declarations(f"overflow:{value}")[0]).clipped is clips


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("0.05em", Flag.ON),
        ("0.05rem", Flag.ON),
        ("0.05ex", Flag.ON),
        ("1%", Flag.ON),
        ("0.01vw", Flag.ON),
        ("0.05cqw", Flag.ON),
        ("calc(0.05em)", Flag.ON),
        ("0.1em", Flag.INHERIT),
        ("80%", Flag.INHERIT),
        ("1rem", Flag.INHERIT),
        ("1vw", Flag.INHERIT),
        ("1foo", Flag.INHERIT),
    ],
)
def test_a_tiny_relative_font_size_hides(value: str, expected: Flag) -> None:
    assert _tiny(f"font-size:{value}") is expected


def test_background_image_and_clip_fail_closed() -> None:
    for css in (
        "background-image:var(--g)",
        "background-clip:text",
        "-webkit-background-clip:text",
        "background-clip:border-box text",
        "background-clip:var(--c)",
    ):
        assert evaluate(parse_declarations(css)[0]).background == UNKNOWN, css
    for css in ("background-clip:border-box", "-webkit-background-clip:padding-box"):
        assert evaluate(parse_declarations(css)[0]).background is None, css


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("#fff", (255, 255, 255)),
        ("transparent", "transparent"),
        ("oklch(1 0 0)", UNKNOWN),
        ("var(--c)", UNKNOWN),
        ("currentcolor", CURRENT),
        ("inherit", INHERITED),
        ("unset", INHERITED),
        ("initial", CURRENT),
        ("revert", UNKNOWN),
        ("revert-layer", UNKNOWN),
    ],
)
def test_text_fill_colour_is_modelled_or_unknown(value: str, expected: ColorValue) -> None:
    style = evaluate(parse_declarations(f"-webkit-text-fill-color:{value}")[0])
    assert style.text_fill == expected
    assert style.fill is None
    assert style.color is None


@pytest.mark.parametrize(
    "value",
    [
        f"rgb({a}, {b}, {c}, {d})"
        for a, b, c, d in [("1e308%", "0", "0", "1"), ("0", "-1e308%", "0", "1e999")]
    ]
    + [
        f"{name}({args})"
        for name in ("rgb", "rgba", "hsl", "hsla", "hwb")
        for args in (
            "1e308% 1e308% 1e308%",
            "-1e308 1e308 1e999",
            "1e999 0% 0%",
            "0 1e999% 0%",
            "0 0% 0% / -1e999",
            "1e-999 1e-999 1e-999",
            "1e308deg 50% 50%",
            "1e308turn 50% 50%",
            "0 1e308% 1e308%",
        )
    ],
)
def test_a_non_finite_colour_never_raises(value: str) -> None:
    for name in ("color", "background", "background-color", "-webkit-text-fill-color"):
        evaluate(parse_declarations(f"{name}:{value}")[0])


def _scope(values: dict[str, str] | None, blocked: tuple[str, ...] = ()) -> Scope | None:
    return None if values is None else Scope.root(frozenset(blocked)).child(values)


def _tiny_in(css: str, values: dict[str, str] | None, blocked: tuple[str, ...] = ()) -> Flag | None:
    return evaluate(parse_declarations(css)[0], _scope(values, blocked)).tiny


@pytest.mark.parametrize(
    ("css", "values", "expected"),
    [
        ("font-size:var(--z)", {"--z": "0px"}, Flag.ON),
        ("font-size:var(--z)", {"--z": "13px"}, Flag.OFF),
        ("font-size:var(--z)", {}, Flag.ON),
        ("font-size:var(--z, 13px)", {}, Flag.OFF),
        ("font-size:var(--z, 0px)", {}, Flag.ON),
        ("font-size:var(--z, 0px)", {"--z": "13px"}, Flag.OFF),
        ("font-size:var(--z, 13px)", {"--z": "0px"}, Flag.ON),
        ("font-size:var(--z", {"--z": "13px"}, Flag.OFF),
        ("font-size:var(z)", {"--z": "13px"}, Flag.ON),
        ("font-size:calc(var(--z) * 1)", {"--z": "13px"}, Flag.INHERIT),
        ("font-size:env(x, 13px)", {}, Flag.ON),
        ("font-size:var(--z)", None, Flag.ON),
        ("font-size:var(--z, 13px)", None, Flag.ON),
        ("font-size:xvar(--z, 13px)", {}, Flag.ON),
        ("font-size:var(--Z)", {"--z": "13px"}, Flag.ON),
        ("font-size:var(--z)", {"--Z": "13px"}, Flag.ON),
        ("font-size:var(--z, 13px)", {"--Z": "0px"}, Flag.OFF),
        ("font-size:var(--Z)", {"--Z": "13px"}, Flag.OFF),
        ("font-size:VAR(--Z)", {"--Z": "13px"}, Flag.OFF),
    ],
)
def test_variables_resolve_from_the_scope_else_the_fallback(
    css: str, values: dict[str, str] | None, expected: Flag
) -> None:
    assert _tiny_in(css, values) is expected


@pytest.mark.parametrize(
    ("css", "values"),
    [
        ("font-size:var(--a)", {"--a": "var(--b)", "--b": "13px"}),
        ("font-size:var(--a, 13px)", {"--a": "var(--b)", "--b": "13px"}),
        ("font-size:var(--a, 0px)", {"--a": "var(--b, 13px)"}),
        ("font-size:var(--a)", {"--a": "var(--a)"}),
        ("font-size:var(--a, var(--b, 13px))", {}),
        ("font-size:var(--a, var(--b))", {"--b": "13px"}),
        ("font-size:var(--a, env(x, 13px))", {}),
        ("font-size:var(--a)", {"--a": "env(x, 13px)"}),
    ],
)
def test_a_value_or_fallback_that_reads_var_is_no_value(css: str, values: dict[str, str]) -> None:
    assert _tiny_in(css, values) is Flag.ON


@pytest.mark.parametrize("keyword", ["initial", "inherit", "unset", "revert", "revert-layer"])
def test_a_css_wide_keyword_value_is_unresolvable(keyword: str) -> None:
    assert _tiny_in("font-size:var(--z, 13px)", {"--z": keyword}) is Flag.ON
    assert _tiny_in("font-size:var(--z)", {"--z": f" {keyword} "}) is Flag.ON


def test_a_blocked_name_never_resolves_not_even_to_its_fallback() -> None:
    assert _tiny_in("font-size:var(--z)", {"--z": "13px"}, ("--z",)) is Flag.ON
    assert _tiny_in("font-size:var(--z, 13px)", {}, ("--z",)) is Flag.ON
    assert _tiny_in("font-size:var(--z, 13px)", {"--y": "0px"}, ("--y",)) is Flag.OFF


def test_a_child_scope_shares_its_parents_blocked_names_and_budget() -> None:
    root = Scope.root(frozenset({"--b"}))
    assert root.child({}) is root
    child = root.child({"--a": "13px", "--b": "13px"})
    assert child.blocked == root.blocked
    assert child.budget is root.budget
    assert evaluate(parse_declarations("font-size:var(--a)")[0], child).tiny is Flag.OFF
    assert evaluate(parse_declarations("font-size:var(--b)")[0], child).tiny is Flag.ON
    nearer = child.child({"--a": "0px"})
    assert evaluate(parse_declarations("font-size:var(--a)")[0], nearer).tiny is Flag.ON


def test_a_value_fallback_or_result_is_limited_in_length() -> None:
    long = "calc(" + "1px + " * MAX_VAR_VALUE_CHARS + "1px)"
    assert _tiny_in("font-size:var(--z)", {"--z": long}) is Flag.ON
    assert _tiny_in("font-size:var(--z, " + long + ")", {}) is Flag.ON
    edge = "a" * MAX_VAR_VALUE_CHARS
    assert _tiny_in("font-size:var(--z)", {"--z": edge}) is Flag.INHERIT
    assert _tiny_in("font-size:var(--z)", {"--z": edge + "a"}) is Flag.ON
    assert _tiny_in("font-size:var(--z, " + edge + ")", {}) is Flag.INHERIT
    assert _tiny_in("font-size:var(--z, " + edge + "a)", {}) is Flag.ON


def test_the_resolved_value_is_limited_as_a_whole() -> None:
    half, over = "a" * (MAX_VAR_VALUE_CHARS // 2), "a" * (MAX_VAR_VALUE_CHARS // 2 + 1)
    pair = {"--a": half, "--b": half}
    assert _tiny_in("font-size:var(--a)var(--b)", pair) is Flag.INHERIT
    assert _tiny_in("font-size:var(--a)var(--b)", {"--a": half, "--b": over}) is Flag.ON
    assert _tiny_in("font-size:var(--a)var(--z, " + over + ")", {"--a": half}) is Flag.ON
    head = half[:-1] + "."
    assert _tiny_in("font-size:" + head + "var(--a)", {"--a": half}) is Flag.INHERIT
    assert _tiny_in("font-size:" + head + "var(--a)", {"--a": over}) is Flag.ON
    assert _tiny_in("font-size:" + "a" * MAX_VAR_VALUE_CHARS + ".var(--a)", {"--a": "1"}) is Flag.ON
    assert _tiny_in("font-size:var(--a)" + half, {"--a": half}) is Flag.INHERIT
    assert _tiny_in("font-size:var(--a)" + over, {"--a": half}) is Flag.ON
    assert _tiny_in("font-size:var(--a)" + "a" * MAX_VAR_VALUE_CHARS, {"--a": "1"}) is Flag.ON


def test_an_oversize_value_ends_the_resolution_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    reads: list[str] = []
    read = Scope.get

    def counting(self: Scope, name: str) -> str | None:
        reads.append(name)
        return read(self, name)

    monkeypatch.setattr(Scope, "get", counting)
    scope = _scope({"--a": "a" * (MAX_VAR_VALUE_CHARS + 1)})
    declaration = parse_declarations("font-size:" + "var(--a)" * 50)[0]
    assert evaluate(declaration, scope).tiny is Flag.ON
    assert reads == ["--a"]


def test_the_characters_scanned_per_part_are_limited() -> None:
    scope = Scope.root().child({"--a": "13px"})
    declaration = parse_declarations("font-size:var(--a)")[0]
    before = scope.budget.left
    assert evaluate(declaration, scope).tiny is Flag.OFF
    assert before - scope.budget.left == len("var(--a)")
    scope.budget.left = len("var(--a)") - 1
    assert evaluate(declaration, scope).tiny is Flag.ON
    assert MAX_VAR_SCAN_CHARS > 1000
    flood = f"font-size:calc({' + '.join(['var(--a)'] * 20)})"
    scope = Scope.root().child({"--a": "1px"})
    scope.budget.left = 100
    assert evaluate(parse_declarations(flood)[0], scope).tiny is Flag.ON
    assert scope.budget.left < 0


def test_custom_property_names_keep_their_case_and_values_do_not() -> None:
    assert parse_declarations("--Z:0px;--z:13px")[0] == [
        ("--Z", "0px", False),
        ("--z", "13px", False),
    ]
    assert parse_declarations("--Z:#FFF")[0] == [("--Z", "#fff", False)]
    assert parse_declarations("--Z:var(--Foo, #FFF)")[0] == [("--Z", "var(--Foo, #fff)", False)]
    assert parse_declarations("COLOR:RED")[0] == [("color", "red", False)]


def test_a_name_written_with_an_escape_never_resolves() -> None:
    escaped = parse_declarations("--\\78:16px")[0]
    assert [(n, v) for n, v, _ in escaped] == [("--x", "\x00")]
    scope = Scope.root().child(custom_properties(escaped)[0])
    assert evaluate(parse_declarations("font-size:var(--x, 13px)")[0], scope).tiny is Flag.ON
    plain = Scope.root().child(custom_properties(parse_declarations("--x:16px")[0])[0])
    assert evaluate(parse_declarations("font-size:var(--x)")[0], plain).tiny is Flag.OFF
    assert evaluate(parse_declarations("font-size:var(--\\78, 13px)")[0], plain).tiny is Flag.ON
    assert evaluate(parse_declarations("font-size:var(--x /**/y, 13px)")[0], plain).tiny is Flag.ON


@pytest.mark.parametrize(
    ("rule", "blocked", "expected"),
    [
        (".a{font-size:var(--s, 13px)}", (), Flag.OFF),
        (".a{font-size:var(--s, 0px)}", (), Flag.ON),
        (".a{font-size:var(--s)}", (), Flag.ON),
        (".a{font-size:var(--s, var(--t, 13px))}", (), Flag.ON),
        (".a{font-size:var(--s, env(x, 13px))}", (), Flag.ON),
        (".a{font-size:var(--s, 13px)}", ("--s",), Flag.ON),
        (".a{font-size:var(--s, 13px)}", ("--t",), Flag.OFF),
        (".a{font-size:var(--s, 13px)}", (ALL_NAMES,), Flag.ON),
        (".a{font-size:0;font-size:var(--s, 13px)}", (), Flag.OFF),
        (".a{font-size:var(--s, 13px);font-size:0}", (), Flag.ON),
        ("html{--s:13px}.a{font-size:var(--s)}", (), Flag.ON),
        ("html{--s:13px}.a{font-size:var(--s, 0px)}", (), Flag.ON),
    ],
)
def test_a_sheet_rule_never_reads_a_custom_property(
    rule: str, blocked: tuple[str, ...], expected: Flag
) -> None:
    sheet = parse_stylesheet(rule, Scope.root(frozenset(blocked)))
    assert sheet.style_for("b", ["a"], None).tiny is expected


def test_a_sheet_rule_keeps_its_declarations_when_one_reads_a_variable() -> None:
    sheet = parse_stylesheet(".a{font-size:var(--s);color:red}")
    style = sheet.style_for("b", ["a"], None)
    assert style.tiny is Flag.ON
    assert style.color == (255, 0, 0)


@pytest.mark.parametrize(
    ("sheet", "names"),
    [
        ("@media screen{.a{--m:1}}", {"--m"}),
        (".b .c{--d:1}.e{.f{--n:1}}", {"--d", "--n"}),
        ('.a{content:"}";--x:0px}', {"--x"}),
        (".a{content:'}'; --d:none}", {"--d"}),
        (".a{background:url(a}b.png);--u:1}", {"--u"}),
        ('.a{content:"{";--v:1}.b{--w:2}', {"--v", "--w"}),
        (".a{--x/**/:1}", {"--x"}),
        (".a{--x /**/ :1}", {"--x"}),
        (".a{/* --c:1 */}", {"--c"}),
        ("html{--r:1}:root{--q:1}body{--b:1}.ok{--fine:1}", {"--r", "--q", "--b", "--fine"}),
        (".a{--Z:1;--z:2}", {"--Z", "--z"}),
        (".a{--x:1}.b{color:var(--y, red)}", {"--x"}),
        (".a{color:var( --y , red)}", set()),
        (".a{color:VAR(--y)}", set()),
        (".a{color:red}", set()),
        (".a{--a\u20ac:1px}", {"--a\u20ac"}),  # a euro sign is part of the identifier
        (".a{--a\u00e9b:1px;--a:2px}", {"--a\u00e9b", "--a"}),
        (".a{--d\u00b7:1px}", {"--d\u00b7"}),
        (".a{--x\u00e9:0px}", {"--x\u00e9"}),
        (".a{--a\ufffdb:1px}", {"--a\ufffdb"}),
        (".a{--a-b_c9:1px}", {"--a-b_c9"}),
        (".a{--x@y:1px}", {"--x"}),
        (".a{--x!:1px}", {"--x"}),
        (".a{--x[0]:1px}", {"--x"}),
    ],
)
def test_the_custom_properties_a_sheet_mentions(sheet: str, names: set[str]) -> None:
    in_sheets, anywhere = custom_name_sets([sheet], [])
    assert in_sheets == names == anywhere


@pytest.mark.parametrize(
    "sheet",
    [
        ".a{--\\78:1}",
        ".a{color:red\\9}",
        '.a{content:"\\201C"}',
        "@property --p{syntax:'*'}",
        "@PROPERTY --p{syntax:'*'}",
        ".a{color:red}@PrOpErTy --p{syntax:'*'}",
        "@media print{@property --p{syntax:'*'}}",
        "@import url(a.css);@property --p{syntax:'*'}",
        '@charset "utf-8";@property --p{syntax:"*"}',
        "@layer a;@property --p{syntax:'*'}",
        ".a{color:red}\n@property\n--p{syntax:'*'}",
        ".a{--\u00e9:1px}",
        ".a{--\u20ac:1px}",
        ".a{--\U0001f600:1px}",
        ".a{--a\x00b:1px}",
        ".a{content:'\x00'}",
        ".a{color:var(--\U0001f600, red)}",
        ".a{color:var(--d\u00b7, red)}",
        ".a{color:var(--x\u00b7y)}",
        ".a{color:var(--a.b, red)}",
        ".a{color:var(--a'b, red)}",
        ".a{color:var(red)}",
        ".a{\uff0d\uff0dx:0px}",
        ".a{--a\u2212b:0px}",
        ".a{--a\u2011b:0px}",
        ".a{-\u2013x:0px}",
        ".a{color:var(\u2010\u2010x, red)}",
        ".a{\u00e9-x:0px}",
    ],
)
def test_an_escape_or_a_property_rule_blocks_every_name(sheet: str) -> None:
    in_sheets, anywhere = custom_name_sets([sheet], [])
    assert ALL_NAMES in in_sheets
    assert ALL_NAMES in anywhere
    assert ALL_NAMES in custom_name_sets([], [sheet])[1]


@pytest.mark.parametrize(
    ("inline", "names"),
    [
        ("--Z:1px;--z : 2px", {"--Z", "--z"}),
        ("--a/**/:1", {"--a"}),
        ("color:var(--c, red)", set()),
        ("--c:1;/*", {"--c"}),
        ("color:red", set()),
    ],
)
def test_the_custom_properties_a_style_attribute_mentions(inline: str, names: set[str]) -> None:
    in_sheets, anywhere = custom_name_sets([], [inline])
    assert in_sheets == set()  # inline names do not block inline resolution
    assert anywhere == names


def test_two_translucent_layers_can_compose_to_an_opaque_colour() -> None:
    assert compose((0, 0, 0, 230), (0, 0, 0, 230)) == (0, 0, 0)
    assert compose((0, 0, 0, 128), (0, 0, 0, 128)) == (0, 0, 0, 192)
    assert compose((255, 0, 0, 128), (0, 0, 255, 255)) == (128, 0, 127)
    layers = Backdrop(overlays=frozenset({(0, 0, 0, 230)}))
    stacked = over(layers, layers)
    assert stacked.opaque == {(0, 0, 0)}
    assert not stacked.overlays
    gradient = "linear-gradient(rgba(0,0,0,.9),rgba(0,0,0,.9))"
    css = f"background:{gradient},{gradient}"
    assert evaluate(parse_declarations(css)[0]).background == (0, 0, 0)


def test_a_part_tracks_a_bounded_number_of_custom_properties() -> None:
    scope = Scope.root()
    for index in range(MAX_VAR_CUSTOM_PROPERTIES - 1):
        scope = scope.child({f"--p{index}": "13px"})
    declaration = parse_declarations("font-size:var(--p0)")[0]
    assert not scope.budget.exhausted
    assert evaluate(declaration, scope).tiny is Flag.OFF
    scope = scope.child({"--last": "1px", "--over": "1px"})
    assert scope.budget.exhausted
    assert evaluate(declaration, scope).tiny is Flag.ON


def test_a_scope_links_to_its_parent_and_does_not_copy_it() -> None:
    root = Scope.root().child({"--a": "1px", "--b": "2px"})
    child = root.child({"--b": "3px"})
    assert child.parent is root
    assert child.own == {"--b": "3px"}
    assert (child.get("--a"), child.get("--b"), root.get("--b"), child.get("--c")) == (
        "1px",
        "3px",
        "2px",
        None,
    )


@pytest.mark.parametrize(
    ("css", "values"),
    [
        ("font-size:var(--a)", {"--a": "var(--b)", "--b": "13px"}),
        ("font-size:var(--a, var(--b))", {"--b": "13px"}),
        ("font-size:var(--a)", {"--a": "calc(var(--b))", "--b": "13px"}),
        ("font-size:var(--a)", {"--a": "env(safe-area-inset-top)"}),
        ("font-size:var(--a, env(safe-area-inset-top))", {}),
    ],
)
def test_variables_are_not_chained(css: str, values: dict[str, str]) -> None:
    assert _tiny_in(css, values) is Flag.ON


def test_an_important_custom_property_is_kept_apart() -> None:
    assert custom_properties(parse_declarations("--a:1;--a:2 !important;--b:3")[0]) == (
        {"--a": "1", "--b": "3"},
        {"--a": "2"},
    )


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("translate(10, 20) rotate(5)", "translate(10px, 20px) rotate(5deg)"),
        ("translate(10 20)", "translate(10px, 20px)"),
        ("translate(10px,20px)", "translate(10px, 20px)"),
        ("rotate(45)", "rotate(45deg)"),
        ("rotate(45deg)", "rotate(45deg)"),
        ("rotate(45 10 10)", "rotate(45deg, 10px, 10px)"),
        ("scale(2 3)", "scale(2, 3)"),
        ("matrix(1 0 0 1 5 5)", "matrix(1, 0, 0, 1, 5, 5)"),
        ("skewx(10)", "skewx(10deg)"),
        ("", ""),
    ],
)
def test_an_svg_transform_attribute_is_read_as_css(value: str, expected: str) -> None:
    assert svg_transform(value) == expected


@pytest.mark.parametrize(
    ("css", "hides"),
    [
        ("fill-opacity:0", True),
        ("fill-opacity:0.5", False),
        ("fill-opacity:1", False),
        ("filter:none", False),
        ("filter:blur(1px)", False),
        ("filter:blur(2px)", True),
        ("filter:opacity(0)", True),
        ("filter:var(--f)", True),
        ("-webkit-filter:none", False),
        ("-webkit-filter:blur(1px)", False),
        ("-webkit-filter:blur(2px)", True),
        ("-webkit-filter:var(--f)", True),
    ],
)
def test_fill_opacity_and_filter(css: str, hides: bool) -> None:
    assert _direct(css) is hides


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("#fff", (255, 255, 255)),
        ("none", UNKNOWN),
        ("transparent", "transparent"),
        ("url(#grad)", UNKNOWN),
        ("currentcolor", CURRENT),
        ("inherit", INHERITED),
        ("unset", INHERITED),
        ("initial", (0, 0, 0)),
        ("revert", UNKNOWN),
        ("revert-layer", UNKNOWN),
    ],
)
def test_the_svg_fill_colours_the_text(value: str, expected: ColorValue) -> None:
    assert evaluate(parse_declarations(f"fill:{value}")[0]).fill == expected


@pytest.mark.parametrize(
    ("css", "dark"),
    [
        ("color-scheme:dark", True),
        ("color-scheme:light dark", True),
        ("color-scheme:only dark", True),
        ("color-scheme:var(--s)", True),
        ("color-scheme:light", False),
        ("color-scheme:normal", False),
        ("color-scheme:only light", False),
    ],
)
def test_a_colour_scheme_admitting_dark_is_recorded(css: str, dark: bool) -> None:
    assert evaluate(parse_declarations(css)[0]).dark is dark


def test_an_image_without_a_known_colour_is_compared_as_white() -> None:
    assert Style(normal=Props(image=True)).background == WHITE
    assert Style(important=Props(image=True)).background == WHITE
    assert Style().background is None
    assert Style(normal=Props(background=(0, 0, 0), image=True)).background == (0, 0, 0)
    assert Style(important=Props(background=(0, 0, 0), image=True)).background == (0, 0, 0)


@pytest.mark.parametrize("prop", ["color", "fill", "-webkit-text-fill-color"])
@pytest.mark.parametrize("name", ["windowtext", "canvastext", "buttontext", "linktext", "canvas"])
def test_a_system_colour_is_a_marker_in_every_text_property(prop: str, name: str) -> None:
    style = evaluate(parse_declarations(f"{prop}:{name}")[0])
    value = {"color": style.color, "fill": style.fill}.get(prop, style.text_fill)
    assert value == SYSTEM_PREFIX + name


def test_an_unlisted_system_colour_is_unknown_in_every_scheme() -> None:
    for name in ("buttonface", "graytext", "highlight", "accentcolor"):
        assert _text_color(name) == UNKNOWN


@pytest.mark.parametrize(
    ("declaration", "named"),
    [
        ("background:canvas", True),
        ("background-color:windowtext", True),
        ("background:linear-gradient(to right,#fff,field)", True),
        ("background-image:linear-gradient(canvas,#fff)", True),
        ("background:url(canvas.png)", False),
        ("background:#fff", False),
        ("background:canvas;background:#fff", False),
        ("background-color:canvas;background-color:#fff", False),
        ("background:#fff;background-color:canvas", True),
    ],
)
def test_a_background_naming_a_system_colour_is_flagged(declaration: str, named: bool) -> None:
    style = evaluate(parse_declarations(declaration)[0])
    assert style.scheme_bg is named
    assert style.background is not None


def test_the_system_colour_flag_follows_its_background_through_the_cascade() -> None:
    named = evaluate(parse_declarations("background:canvas")[0])
    plain = evaluate(parse_declarations("background:#fff")[0])
    assert named.merge(plain).scheme_bg is False
    assert plain.merge(named).scheme_bg is True
    assert named.merge(evaluate(parse_declarations("color:#000")[0])).scheme_bg is True
    sheet = parse_stylesheet(".k{background:window}")
    assert sheet.style_for("div", ["k"], None).scheme_bg is True


@pytest.mark.parametrize(
    ("value", "dark"),
    [
        ("dark", True),
        ("light dark", True),
        ("only dark", True),
        ("light, dark", True),
        ("var(--x)", True),
        ("fail-closed()", True),
        ("light", False),
        ("normal", False),
        ("only light", False),
        ("inherit", False),
        ("unset", False),
        ("initial", False),
        ("revert", False),
        ("revert-layer", True),
        ("light inherit", True),
        ("", False),
    ],
)
def test_a_colour_scheme_admits_dark_unless_it_is_only_light_or_normal(
    value: str, dark: bool
) -> None:
    assert admits_dark(value) is dark


def test_a_root_rule_carries_its_colour_scheme_to_the_html_element_only() -> None:
    sheet = parse_stylesheet(":root{color-scheme:dark}")
    assert sheet.style_for("html", [], None).dark
    assert not sheet.style_for("body", [], None).dark
    assert not sheet.dark_only


def test_a_colour_scheme_in_a_rule_the_sheet_does_not_model_applies_to_the_document() -> None:
    for css in ("html:root{color-scheme:dark}", "*{color-scheme:dark}", "a>b{color-scheme:dark}"):
        assert parse_stylesheet(css).dark_only, css
    assert parse_stylesheet("@media print{body{color-scheme:light dark}}").scheme
    assert parse_stylesheet("@media print{body{color-scheme:light dark}}").admits_dark
    assert not parse_stylesheet("@media print{body{color-scheme:light dark}}").dark_only
    assert not parse_stylesheet("@media print{body{color-scheme:light}}").admits_dark
    assert not parse_stylesheet("div{color-scheme:dark}").admits_dark


@pytest.mark.parametrize(
    ("declaration", "dark", "light"),
    [
        ("color-scheme:dark", True, False),
        ("color-scheme:light", False, True),
        ("color-scheme:dark;color-scheme:light", True, True),
        ("color-scheme:light dark", True, True),
        ("color-scheme:only dark", True, False),
        ("color-scheme:inherit", False, True),
        ("color-scheme:", False, False),
        ("color:#000", False, False),
    ],
)
def test_a_declared_colour_scheme_is_tracked_apart_from_dark(
    declaration: str, dark: bool, light: bool
) -> None:
    style = evaluate(parse_declarations(declaration)[0])
    assert style.dark is dark
    assert style.scheme_light is light
    assert style.scheme_set is (dark or light)


def test_a_colour_scheme_in_an_unmodelled_rule_is_noted_whatever_it_says() -> None:
    for css in ("html:not(.q){color-scheme:light}", "@media print{html{color-scheme:light}}"):
        sheet = parse_stylesheet(css)
        assert sheet.scheme and not sheet.dark_only, css
    assert not parse_stylesheet("html{color-scheme:light}").scheme
    assert parse_stylesheet("html{color-scheme:light}").style_for("html", [], None).scheme_set


@pytest.mark.parametrize(
    ("declaration", "bare"),
    [
        ("background-image:url(x)", True),
        ("background:url(x) no-repeat", True),
        ("background:transparent url(x)", True),
        ("background:#fff url(x)", False),
        ("background:url(x),#fff", False),
        ("background:#fff", False),
        ("background:linear-gradient(#fff,#000)", False),
        ("background:url(x);background:#fff", False),
    ],
)
def test_an_image_with_no_opaque_colour_under_it_is_bare(declaration: str, bare: bool) -> None:
    assert evaluate(parse_declarations(declaration)[0]).bare_image is bare


@pytest.mark.parametrize(
    ("value", "only"),
    [
        ("dark", True),
        ("only dark", True),
        ("var(--x)", True),
        ("light, dark", True),
        ("light dark", False),
        ("dark light", False),
        ("light", False),
        ("normal", False),
        ("inherit", False),
        ("", False),
    ],
)
def test_a_colour_scheme_admits_only_dark_when_it_names_dark_and_no_light(
    value: str, only: bool
) -> None:
    assert admits_only_dark(value) is only


def test_a_dark_only_scheme_is_tracked_apart_from_a_light_dark_one() -> None:
    style = evaluate(parse_declarations("color-scheme:light dark")[0])
    assert style.dark and not style.dark_only and style.scheme_light
    assert not parse_stylesheet("*{color-scheme:light dark}").dark_only
    assert parse_stylesheet("*{color-scheme:light dark}").admits_dark
    assert parse_stylesheet("*{color-scheme:only dark}").dark_only


def test_a_legacy_background_image_is_bare_until_a_colour_is_declared() -> None:
    from mailferret.content.css import Props

    image = Style(normal=Props(image=True))
    assert image.bare_image
    assert not Style(normal=Props(image=True, background=(255, 255, 255))).bare_image


@pytest.mark.parametrize("value", ["normal", "inherit", "initial", "unset", "revert"])
def test_a_scheme_reset_is_tracked(value: str) -> None:
    assert evaluate(parse_declarations(f"color-scheme:{value}")[0]).scheme_reset
    assert not evaluate(parse_declarations("color-scheme:light")[0]).scheme_reset
    assert not evaluate(parse_declarations("color-scheme:dark")[0]).scheme_reset


# --- contrast, fades, filters and blend modes (#310, #311) ------------------------------------

GREY = st.integers(0, 255)
SHADE = st.tuples(GREY, GREY, GREY)


@settings(max_examples=300, deadline=None)
@given(SHADE, SHADE)
def test_faint_is_symmetric_and_an_equal_colour_is_faint(one: Color, other: Color) -> None:
    assert faint(one, other) is faint(other, one)
    assert faint(one, one)


@pytest.mark.parametrize(
    ("text", "backdrop", "hidden"),
    [
        ((254, 254, 254), WHITE, True),
        ((245, 245, 245), WHITE, True),
        ((238, 238, 238), WHITE, False),  # #eee on white: the nearest ordinary grey kept
        ((153, 153, 153), WHITE, False),
        ((17, 17, 17), (0, 0, 0), True),
        ((26, 26, 26), (0, 0, 0), False),
        ((255, 0, 0), (0, 0, 0), False),
    ],
)
def test_faint_compares_by_the_wcag_contrast_ratio(
    text: Color, backdrop: Color, hidden: bool
) -> None:
    assert faint(text, backdrop) is hidden


def test_a_channel_between_two_steps_is_faint_if_either_rounding_is() -> None:
    assert faint((Fraction(255, 2),) * 3, (128, 128, 128))  # 127.5 may round onto 128
    assert faint((Fraction(255, 2),) * 3, (127, 127, 127))
    assert not faint((Fraction(255, 2),) * 3, (255, 255, 255))


def test_the_threshold_sits_between_a_five_percent_fade_and_light_grey() -> None:
    black = (0, 0, 0)
    assert faint(painted(black, Fraction(13, 255), WHITE, WHITE), WHITE)  # opacity .05
    assert not faint(painted(black, Fraction(15, 255), WHITE, WHITE), WHITE)  # opacity .06
    assert not faint((238, 238, 238), WHITE)


def test_painted_text_moves_toward_the_backdrop_with_its_alpha() -> None:
    assert painted((0, 0, 0), 1, WHITE, WHITE) == (0, 0, 0)
    assert painted((0, 0, 0), Fraction(1, 2), WHITE, WHITE) == (Fraction(255, 2),) * 3
    # a faded group paints white as 127.5 over black: the text moves from there, not from white
    seen = (Fraction(255, 2),) * 3
    assert painted((0, 0, 0), Fraction(1, 2), WHITE, seen) == (0, 0, 0)


def test_a_blend_is_exact_until_it_is_compared() -> None:
    assert blend((0, 0, 0, 100), (1, 1, 1)) == (Fraction(31, 51),) * 3
    assert blend((0, 0, 0, 128), WHITE) == (127, 127, 127)
    assert all(type(c) is int for c in blend((0, 0, 0, 128), WHITE))


@pytest.mark.parametrize(
    ("css", "opacity", "filtered", "fill"),
    [
        ("opacity:.5", Fraction(128, 255), 1, 1),
        ("opacity:50%", Fraction(128, 255), 1, 1),
        ("opacity:calc(5%)", Fraction(13, 255), 1, 1),
        ("opacity:2", 1, 1, 1),
        ("opacity:junk", 1, 1, 1),
        ("filter:opacity(.05)", 1, Fraction(13, 255), 1),
        ("-webkit-filter:opacity(5%) blur(1px)", 1, Fraction(13, 255), 1),
        ("filter:opacity(150%)", 1, 1, 1),
        ("filter:opacity()", 1, 1, 1),
        ("fill-opacity:.2", 1, 1, Fraction(51, 255)),
        ("opacity:.5;opacity:1", Fraction(128, 255), 1, 1),  # a conflict takes the lower
    ],
)
def test_the_fade_an_element_declares(
    css: str, opacity: Fraction, filtered: Fraction, fill: Fraction
) -> None:
    fade = evaluate(parse_declarations(css)[0]).fade
    assert (fade.opacity, fade.filter, fade.fill) == (opacity, filtered, fill)


def test_a_fade_from_a_style_sheet_reaches_the_element() -> None:
    sheet = parse_stylesheet(".k{opacity:.05}p{filter:opacity(.5)}")
    fade = sheet.style_for("p", ["k"], None).fade
    assert fade.group == Fraction(13, 255) * Fraction(128, 255)
    assert sheet.style_for("div", [], None).fade == Fade()


@pytest.mark.parametrize(
    ("css", "blur"),
    [
        ("filter:blur(1px)", 1),
        ("filter:blur(.75pt)", 1),
        ("filter:blur(.05em)", 0.8),
        ("filter:blur()", 0),
        ("filter:opacity(.5) blur(.5px)", Fraction(1, 2)),
        ("filter:blur(.5px);filter:blur(1px)", 1),  # a conflict takes the larger
        ("filter:none", 0),
        ("filter:blur(2px)", 0),  # hidden on its own instead
    ],
)
def test_the_blur_an_element_declares(css: str, blur: float) -> None:
    assert float(evaluate(parse_declarations(css)[0]).fade.blur) == pytest.approx(blur)


def test_inherit_applies_the_parents_own_fade_again() -> None:
    own = evaluate(parse_declarations("opacity:inherit;filter:inherit")[0]).fade
    parent = Fade(opacity=Fraction(1, 2), filter=Fraction(1, 3), fill=Fraction(1, 5))
    assert own.resolve(parent) == Fade(opacity=Fraction(1, 2), filter=Fraction(1, 3))
    assert evaluate(parse_declarations("fill-opacity:inherit")[0]).fade == Fade()
    blurred = Fade(blur=Fraction(3, 5))
    assert own.resolve(blurred).blur == Fraction(3, 5)


@pytest.mark.parametrize(
    "value",
    [
        "none",
        "initial",
        "blur(1px)",
        "blur(0)",
        "blur()",
        "blur(.75pt)",
        "blur(.05em)",
        "opacity(.6)",
        "drop-shadow(1px 1px 2px #000)",
        "drop-shadow(rgba(0,0,0,.5) 0 0)",
        "opacity(.8) blur(1px) drop-shadow(1px 1px #333)",
        "opacity(.5",  # closed by the end of the declaration
    ],
)
def test_a_benign_filter_is_kept(value: str) -> None:
    assert not _direct(f"filter:{value}")


@pytest.mark.parametrize(
    "value",
    [
        "brightness(0)",
        "brightness(1.2)",
        "contrast(0)",
        "invert(1)",
        "grayscale(1)",
        "sepia(1)",
        "saturate(0)",
        "hue-rotate(180deg)",
        "blur(2px)",
        "blur(.5em)",
        "blur(1vw)",
        "blur(-1px)",
        "blur(calc(1px))",
        "url(#f)",
        "custom(1)",
        "opacity(.5) opacity(.5)",
        "blur(1px) blur(1px)",
        "opacity(-1)",
        "opacity(.5px)",
        "opacity(.5, .5)",
        "opacity(.5)blur(1px)",
        "-webkit-opacity(.5)",
        "drop-shadow(1px)",
        "drop-shadow(1px 1px -2px #000)",
        "drop-shadow(1px 1px #000 #fff)",
        "drop-shadow(1px 1px 1px 1px)",
        "opacity(0.001)",
        "garbage",
    ],
)
def test_any_other_filter_hides(value: str) -> None:
    assert _direct(f"filter:{value}")


@pytest.mark.parametrize(
    ("css", "hides"),
    [
        ("mix-blend-mode:normal", False),
        ("mix-blend-mode:initial", False),
        ("mix-blend-mode:unset", False),
        ("mix-blend-mode:revert", False),
        ("mix-blend-mode:screen", True),
        ("mix-blend-mode:difference", True),
        ("mix-blend-mode:multiply", True),
        ("mix-blend-mode:inherit", True),
        ("mix-blend-mode:revert-layer", True),
        ("mix-blend-mode:var(--m)", True),
        ("background-blend-mode:normal", False),
        ("background-blend-mode:normal, normal", False),
        ("background-blend-mode:normal, multiply", True),
        ("backdrop-filter:none", False),
        ("backdrop-filter:invert(1)", True),
        ("backdrop-filter:blur(2px)", True),
        ("-webkit-backdrop-filter:invert(1)", True),
        ("isolation:isolate", False),
    ],
)
def test_a_blend_mode_or_backdrop_filter_other_than_normal_hides(css: str, hides: bool) -> None:
    assert _direct(css) is hides


@pytest.mark.parametrize(
    ("value", "dark"),
    [
        ("light dark", True),
        ("dark light", True),
        ("only dark", True),
        ("dark", True),
        ("light", False),
        ("normal", False),
        ("inherit", False),
        ("light foo", False),
        ("var(--s)", False),
        ("", False),
    ],
)
def test_a_scheme_surely_selects_dark_only_when_it_names_nothing_else(
    value: str, dark: bool
) -> None:
    assert selects_dark(value) is dark


def test_a_scheme_that_may_keep_light_is_tracked_from_a_style_sheet() -> None:
    sheet = parse_stylesheet(":root{color-scheme:light dark}html{color-scheme:light}")
    assert sheet.style_for("html", [], None).keeps_light
    assert (
        not parse_stylesheet(":root{color-scheme:light dark}")
        .style_for("html", [], None)
        .keeps_light
    )


# The integer judge against the formulas it stands for.

_STEP = st.integers(0, 255).map(lambda n: Fraction(n, 255))
_ALPHA = st.lists(st.integers(1, 255), min_size=1, max_size=3).map(
    lambda steps: math.prod((Fraction(step, 255) for step in steps), start=Fraction(1))
)
_EXACT = st.one_of(
    GREY,
    st.builds(
        lambda n, k: Fraction(n, 255**k), st.integers(0, 255 * 255**3), st.integers(1, 3)
    ).map(lambda value: min(value, Fraction(255))),
)
_EXACT_SHADE = st.tuples(_EXACT, _EXACT, _EXACT)
_PAIR = st.one_of(
    _EXACT_SHADE.map(lambda shade: (shade, shade)), st.tuples(_EXACT_SHADE, _EXACT_SHADE)
)


def _contrast_faint(text: tuple[Fraction | int, ...], backdrop: tuple[Fraction | int, ...]) -> bool:
    """The WCAG ratio over every rounding of every channel, in exact rationals."""

    def luminance(shade: tuple[int, ...]) -> Fraction:
        return sum(
            (Fraction(w, 10_000) * Fraction(css_module._LINEAR[c], 10**9))
            for w, c in zip((2126, 7152, 722), shade, strict=True)
        )

    def roundings(shade: tuple[Fraction | int, ...]) -> list[tuple[int, ...]]:
        return list(itertools.product(*({math.floor(c), math.ceil(c)} for c in shade)))

    flare = Fraction(1, 20)
    for one in roundings(text):
        for other in roundings(backdrop):
            dark, light = sorted((luminance(one), luminance(other)))
            if (light + flare) / (dark + flare) < Fraction(9, 8):
                return True
    return False


@settings(max_examples=300, deadline=None)
@given(_EXACT_SHADE, _EXACT_SHADE)
def test_faint_is_the_wcag_ratio_under_any_rounding(text: Shade, backdrop: Shade) -> None:
    assert faint(text, backdrop) is _contrast_faint(text, backdrop)


@settings(max_examples=300, deadline=None)
@given(st.lists(_PAIR, min_size=1, max_size=6), SHADE, st.one_of(st.just(Fraction(1)), _ALPHA))
def test_backdrops_judge_as_the_painted_text_would(
    pairs: list[tuple[Shade, Shade]], text: Color, alpha: Fraction
) -> None:
    expected = any(faint(painted(text, alpha, under, seen), seen) for under, seen in pairs)
    assert backdrops(pairs).faint(text, alpha) is expected
    assert backdrops(pairs).faint(text, _exact(alpha)) is expected


@settings(max_examples=200, deadline=None)
@given(
    st.lists(_PAIR, min_size=1, max_size=4),
    st.lists(
        st.one_of(st.none(), st.tuples(_EXACT_SHADE, st.integers(0, 255))), min_size=1, max_size=3
    ),
    _ALPHA,
    SHADE,
)
def test_a_layer_in_a_faded_group_shows_as_painted_exactly(
    pairs: list[tuple[Shade, Shade]],
    layers: list[tuple[Shade, int] | None],
    fade: Fraction,
    text: Color,
) -> None:
    expected: set[tuple[Shade, Shade]] = set()
    for under, seen in pairs:
        for layer in layers:
            if layer is None:
                expected.add((under, seen))
                continue
            colour, alpha = layer
            share = Fraction(alpha, 255)
            expected.add(
                (painted(colour, share, under, under), painted(colour, share * fade, under, seen))
            )
    dimmed = backdrops(pairs).under(layers, fade)
    assert set(dimmed.pairs) == expected
    assert dimmed.faint(text, fade) is any(
        faint(painted(text, fade, under, seen), seen) for under, seen in expected
    )


def _exact(value: Fraction) -> Fraction | int:
    return value.numerator if value.denominator == 1 else value


@pytest.mark.parametrize(
    "pairs",
    [
        [(WHITE, WHITE)],
        [((0, 0, 0), (0, 0, 0))],
        [((Fraction(255, 2),) * 3, (Fraction(255, 2),) * 3)],
        [(WHITE, (Fraction(1000, 51), Fraction(40, 3), 7))],
    ],
)
@pytest.mark.parametrize("alpha", [Fraction(13, 255), Fraction(128, 255), Fraction(2600, 65025)])
def test_backdrops_agree_with_painted_text_on_every_level_of_each_channel(
    pairs: list[tuple[Shade, Shade]], alpha: Fraction
) -> None:
    table = backdrops(pairs)
    for level in range(256):
        # one channel varied against the others at full: each rounding of it reaches the threshold
        for text in (
            (level, level, level),
            (level, 0, 0),
            (level, 255, 255),
            (255, level, 255),
            (255, 255, level),
            (0, level, 0),
            (0, 0, level),
        ):
            expected = any(faint(painted(text, alpha, u, s), s) for u, s in pairs)
            assert table.faint(text, alpha) is expected, text


_LEVEL = st.tuples(
    st.lists(st.tuples(_EXACT_SHADE, st.integers(1, 255)), min_size=1, max_size=2), _ALPHA
)


def _within(value: Fraction | int, low: Fraction | int, width: Fraction) -> bool:
    return low <= value <= low + width


@settings(max_examples=150, deadline=None)
@given(st.lists(_PAIR, min_size=1, max_size=3), st.lists(_LEVEL, min_size=2, max_size=6), SHADE)
def test_layers_rounded_onto_the_grid_hold_every_exact_colour_and_judge_no_less_faint(
    pairs: list[tuple[Shade, Shade]],
    levels: list[tuple[list[tuple[Shade, int]], Fraction]],
    text: Color,
) -> None:
    exact = set(pairs)
    table = backdrops(pairs)
    fade = Fraction(1)
    for layers, step in levels:
        fade = settle(fade * step)
        exact = {
            (
                painted(colour, Fraction(alpha, 255), under, under),
                painted(colour, Fraction(alpha, 255) * fade, under, seen),
            )
            for under, seen in exact
            for colour, alpha in layers
        }
        table = table.under(layers, fade)
    for under, seen in exact:
        assert any(
            all(
                _within(u * d, lo_u, Fraction(deep))
                for u, lo_u in zip(under, low[4:7], strict=True)
            )
            and all(
                _within(c * d, lo_c, Fraction(wide)) for c, lo_c in zip(seen, low[1:4], strict=True)
            )
            for low in table.layers
            for d, wide, deep in [(low[0], low[7], low[8])]
        )
    if any(faint(painted(text, fade, under, seen), seen) for under, seen in exact):
        assert table.faint(text, fade)
    assert all(abs(value).bit_length() <= 112 for layer in table.layers for value in layer)


def test_a_layer_past_the_grid_is_widened_outward_and_an_exact_one_is_not() -> None:
    grid = css_module._LAYER_GRID
    exact = (255 * 7, 3, 5, 7, 11, 13, 17, 0, 0)
    assert css_module._settled(exact) == exact
    past = (3 * grid + 1, grid + 1, 2 * grid, 0, 5, grid - 1, 3 * grid, 0, 2)
    settled = css_module._settled(past)
    assert settled[0] == grid
    widths = (past[7],) * 3 + (past[8],) * 3
    kept = (settled[7],) * 3 + (settled[8],) * 3
    for value, width, low, wider in zip(past[1:7], widths, settled[1:7], kept, strict=True):
        assert Fraction(low, grid) <= Fraction(value, past[0])
        assert Fraction(value + width, past[0]) <= Fraction(low + wider, grid)


def test_a_blend_past_the_grid_stays_in_its_step() -> None:
    base: Shade = (Fraction(1, 3**50), Fraction(255 * 3**50 - 1, 3**50), Fraction(7, 2))
    for channel, kept in zip(base, blend((0, 0, 0, 1), base), strict=True):
        exact = channel * Fraction(254, 255)
        assert math.floor(kept) == math.floor(exact) and math.ceil(kept) == math.ceil(exact)
        assert kept == exact or kept.denominator <= 2**64


def test_merged_zones_agree_with_each_colour_on_every_grey() -> None:
    texts = [(level, level, level) for level in range(256)]
    for grey in range(0, 256, 7):
        pairs: list[tuple[Shade, Shade]] = [((0, 0, 0), (0, 0, 0)), ((grey,) * 3, (grey,) * 3)]
        pairs.append(((grey, 255 - grey, 128),) * 2)
        table = backdrops(pairs)
        for text in texts:
            assert table.faint(text, 1) is any(faint(text, seen) for _, seen in pairs), text


# --- sizes and scales multiplied down the tree -------------------------------------------------

GRID = Fraction(1, 2**64)


@given(st.fractions(min_value=0, max_value=2**70))
def test_a_settled_value_is_rounded_down_onto_the_grid(value: Fraction) -> None:
    settled = settle(value)
    assert settled <= value and settled.denominator <= 2**64
    assert value - settled < GRID or settled == 2**64


@given(st.lists(st.fractions(min_value=Fraction(1, 10**6), max_value=10**6, max_denominator=10**6)))
def test_a_chain_of_relative_sizes_never_reads_larger_than_its_exact_product(
    factors: list[Fraction],
) -> None:
    size, exact = MEDIUM, MEDIUM[0]
    assert exact is not None
    for factor in factors:
        size = sized(FontSize(factor=factor), size, MEDIUM)
        exact *= factor
    pixels, shrunk = size
    assert pixels is not None and pixels <= exact and shrunk is None


def test_font_size_values_read_as_a_browser_does() -> None:
    assert font_size("12px") == FontSize(px=Fraction(12))
    assert font_size("9pt") == FontSize(px=Fraction(12))
    assert font_size("small") == FontSize(px=Fraction(13))
    assert font_size("90%") == FontSize(factor=Fraction(9, 10))
    assert font_size(".5rem") == FontSize(factor=Fraction(1, 2), root=True)
    assert font_size("smaller") == FontSize(factor=Fraction(5, 6))
    assert font_size("2") == FontSize(cap=Fraction(2))  # pixels where a mail is in quirks mode
    assert font_size("4vw") == font_size("1.2cqw") == FontSize(kept=True)
    assert font_size("calc(1vw)") == FontSize(relative="calc(1vw)")
    assert font_size("max(14px, 1vw)") == FontSize(relative="max(14px, 1vw)")
    assert font_size("clamp(16px, 4vw, 32px)") == FontSize(cap=Fraction(32))
    assert font_size("clamp(7px, 4vw, 32px)") == FontSize(relative="clamp(7px, 4vw, 32px)")
    for junk in ("clamp(14px, 20px, 18px) + 0 * 1vw", "clamp(14px, 20px, 18px) + calc(0 * 1vw)"):
        assert font_size(junk) == FontSize(relative=junk)
    assert font_size("calc(1em)") == FontSize(relative="calc(1em)")
    assert font_size("-1px") is None and font_size("wobble") is None
    assert font_size("inherit") == font_size("unset") == FontSize(factor=ONE)


@pytest.mark.parametrize(
    ("value", "parent", "expected"),
    [
        ("min(.5em, 100px)", (Fraction(16), None), (Fraction(8), None)),
        ("clamp(0px, .5em, 100px)", (Fraction(8), None), (Fraction(4), None)),
        ("min(50%, 100px)", (Fraction(4), None), (Fraction(2), None)),
        ("clamp(12px, 1em, 18px)", (Fraction(40), None), (Fraction(18), None)),
        ("min(.5rem, 100px)", (Fraction(2), None), (Fraction(8), None)),
        ("max(.5em, 10vw)", (Fraction(16), ONE), (None, Fraction(0))),
        ("min(.5em, 10vw)", (Fraction(16), ONE), (None, Fraction(0))),  # a viewport size is any
        ("min(.5em, 100px)", (None, ONE), (None, Fraction(0))),  # any size: read as nothing
        ("calc(1px + 1em)", (None, Fraction(1, 2)), (None, Fraction(0))),
    ],
)
def test_a_math_size_that_reads_the_font_is_evaluated_against_the_parent(
    value: str, parent: Sized, expected: Sized
) -> None:
    declared = font_size(value)
    assert declared == FontSize(relative=value)
    assert sized(declared, parent, MEDIUM) == expected


def test_a_bare_number_never_raises_a_size_it_only_caps() -> None:
    assert sized(FontSize(cap=Fraction(20)), (Fraction(10), ONE), MEDIUM)[0] == 10
    assert sized(FontSize(cap=Fraction(2)), (Fraction(10), ONE), MEDIUM)[0] == 2
    assert sized(FontSize(cap=Fraction(2)), (None, Fraction(1, 2)), MEDIUM) == (2, Fraction(1, 2))


def test_too_small_takes_size_and_scale_together() -> None:
    assert too_small((Fraction(2), None), Fraction(2, 3))
    assert not too_small((Fraction(2), None), Fraction(3, 4))
    third = FontSize(factor=Fraction(3, 10))
    known = sized(third, sized(third, (Fraction(100), None), MEDIUM), MEDIUM)
    assert known[0] == 9 and not too_small(known, ONE)  # a known size is not judged by its shrink
    unknown = sized(third, sized(third, (None, ONE), MEDIUM), MEDIUM)
    assert too_small(unknown, ONE)
    assert too_small((None, Fraction(1, 6)), Fraction(1, 2))
    assert not too_small((None, Fraction(1, 5)), ONE)
    assert too_small(MEDIUM, Fraction(49, 100))


def test_zoom_declarations_take_the_lower_and_none_counts_as_one() -> None:
    grown = Zoom(transform=Fraction(3, 2))
    assert grown.merge(Zoom(transform=ONE)).group == 1
    assert Zoom(transform=Fraction(1, 2)).merge(Zoom(zoom=Fraction(1, 2))).group == Fraction(1, 4)
    inherits = Zoom(inherits=frozenset({"zoom"}))
    assert inherits.resolve(Zoom(zoom=Fraction(3, 5), transform=Fraction(1, 2))).group == Fraction(
        3, 5
    )
    assert evaluate([("transform", "none", False)]).zoom.transform == 1
    assert evaluate([("transform", "scale(.5, 2)", False)]).zoom.transform == Fraction(1, 2)
    assert evaluate([("transform", "scale(2)", False)]).zoom.transform == 1
    assert evaluate([("scale", "1.5 2", False)]).zoom.scale == 1
    assert evaluate([("zoom", "2", False)]).zoom.zoom == 2


@pytest.mark.parametrize(
    "value",
    [
        "calc(3)",
        "calc(2 * 3)",
        "calc(10px / 2px)",
        "min(3, 2)",
        "clamp(1, 12, 20)",
        "calc(pi)",
        "calc(10px * 10px)",
        "calc(10px / 1px)",
        "calc(10px + 2)",
        "calc(50% + 2)",
        "calc(10% * 2%)",
        "calc(1em * 1em)",
    ],
)
def test_a_math_size_that_is_not_a_length_is_read_as_any_size(value: str) -> None:
    assert _tiny(f"font-size:{value}") is Flag.ON
    assert sized(font_size(value), (Fraction(2), ONE), MEDIUM) == (None, Fraction(0))
    assert sized(font_size(value), MEDIUM, MEDIUM) == (None, Fraction(0))


@pytest.mark.parametrize("value", ["calc(2 * 10px)", "calc(10px / 2)", "calc(1px * 12)"])
def test_a_math_size_that_is_a_length_is_still_read(value: str) -> None:
    assert _tiny(f"font-size:{value}") is Flag.INHERIT
    assert sized(font_size(value), MEDIUM, MEDIUM) != (None, Fraction(0))


def _typed(depth: int) -> list[tuple[str, int]]:
    """Every sum, product and quotient over a few leaves, with its dimension (a length is 1)."""
    leaves = [("10px", 1), ("12px", 1), ("3", 0), ("2", 0), ("50%", 1), ("1em", 1)]
    forms = list(leaves)
    for _ in range(depth):
        combined = []
        for (a, da), (b, db) in itertools.product(forms, repeat=2):
            combined.append((f"({a} + {b})", da if da == db else -1))
            combined.append((f"({a} * {b})", da + db if da == 0 or db == 0 else -1))
            combined.append((f"({a} / {b})", da if db == 0 else -1))
        forms += [item for item in combined if item[1] in (-1, 0, 1, 2)][:2000]
    return forms


def test_a_size_whose_type_is_not_a_length_is_always_read_as_any_size() -> None:
    forms = [(expr, dim) for expr, dim in _typed(2) if dim != 1]
    assert len(forms) > 1000
    for expr, _ in forms:
        assert _tiny(f"font-size:calc({expr})") is Flag.ON, expr


@pytest.mark.parametrize("unit", ["lh", "rlh"])
@pytest.mark.parametrize("value", ["1", "2", "20"])
def test_a_line_unit_size_is_read_as_any_size(unit: str, value: str) -> None:
    size = font_size(f"{value}{unit}")
    assert size is not None and size.relative is not None
    assert sized(size, MEDIUM, MEDIUM) == (None, Fraction(0))
    assert sized(size, (None, Fraction(1, 9)), (None, ONE)) == (None, Fraction(0))


@pytest.mark.parametrize("unit", ["cqw", "cqh", "cqi", "cqb", "cqmin", "cqmax"])
def test_every_container_unit_keeps_the_shrink_above_it(unit: str) -> None:
    kept = font_size(f"1{unit}")
    assert kept is not None
    third = FontSize(factor=Fraction(3, 10))
    shrunk = sized(third, sized(third, MEDIUM, MEDIUM), MEDIUM)
    assert sized(kept, shrunk, MEDIUM) == (None, Fraction(9, 100))
    assert too_small(sized(third, sized(kept, shrunk, MEDIUM), MEDIUM), ONE)
    assert sized(font_size("12px"), shrunk, MEDIUM) == (12, None)
