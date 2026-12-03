"""Everything the first C3 release hid stays hidden, and so does its mirror image.

The expected-hidden cases are written out from that release's rules: an offset of -1000 or
less in no unit, px, pt, em or rem on left, right, top, bottom, text-indent or margin-left,
or a constant math function that evaluates that low; ``inset(100%`` clip-path; and a clipped
box with a size of zero or less. The non-offset classes follow: display, visibility, font
size, opacity, ``mso-hide``, transparent and background-coloured text, the ``hidden``
attribute, never-shown elements, simple stylesheet rules and structural content.
"""

from __future__ import annotations

import itertools

import pytest

from mailferret.content.html import NOTE_HIDDEN, html_to_text
from tests.fixtures import corpus

CANARY = corpus.CANARY
OLD_PROPERTIES = ["left", "right", "top", "bottom", "text-indent", "margin-left"]
NEW_PROPERTIES = [
    *OLD_PROPERTIES,
    "margin",
    "margin-right",
    "margin-top",
    "margin-bottom",
    "inset",
    "inset-inline-start",
    "inset-block-end",
    "translate",
]
OLD_UNITS = ["", "px", "pt", "em", "rem"]
MAGNITUDES = ["1000", "1001", "5000", "1e4", "1e9", "1e308"]


def _hidden(css: str) -> bool:
    result = html_to_text(f'<p>a</p><span style="position:absolute;{css}">{CANARY}</span>')
    assert (CANARY not in result.text) == (NOTE_HIDDEN in result.notes), css
    return CANARY not in result.text


@pytest.mark.parametrize(
    ("name", "unit", "magnitude"), list(itertools.product(OLD_PROPERTIES, OLD_UNITS, MAGNITUDES))
)
def test_an_offset_the_first_release_hid_is_still_hidden(
    name: str, unit: str, magnitude: str
) -> None:
    assert _hidden(f"{name}:-{magnitude}{unit}")


@pytest.mark.parametrize(
    "value",
    [
        "calc(-1000px)",
        "calc(0px - 9999px)",
        "min(-5000px, 1px)",
        "max(-5000px, -2000px)",
        "clamp(-9999px, -9999px, -9999px)",
        "-webkit-calc(-9999px)",
        "-moz-calc(-9999px)",
        "calc(-100em * 100)",
        "calc(-infinity * 1px)",
        "calc(nan * 1px)",
        "calc(1px / 0)",
        "calc(-1e9px)",
    ],
)
@pytest.mark.parametrize("name", OLD_PROPERTIES)
def test_a_math_offset_the_first_release_hid_is_still_hidden(name: str, value: str) -> None:
    assert _hidden(f"{name}:{value}")


FAR_BEHIND = ["1000", "5000", "1e9", "1e308"]
FAR_AHEAD = ["2001", "5000", "1e9", "1e308"]


@pytest.mark.parametrize(
    ("name", "sign", "unit", "magnitude"),
    [
        (name, sign, unit, magnitude)
        for name in NEW_PROPERTIES
        for sign, magnitudes in (("-", FAR_BEHIND), ("", FAR_AHEAD))
        for unit in ["px", "pt", "in", "cm", "em"]
        for magnitude in magnitudes
    ],
)
def test_a_far_offset_hides_on_every_side_and_in_either_direction(
    name: str, sign: str, unit: str, magnitude: str
) -> None:
    assert _hidden(f"{name}:{sign}{magnitude}{unit}")


@pytest.mark.parametrize(
    ("name", "sign", "value"),
    list(
        itertools.product(
            NEW_PROPERTIES, ["-", ""], ["0", "1px", "10px", "50px", "99px", "5pt", "2em", "1rem"]
        )
    ),
)
def test_a_near_offset_is_not_hidden(name: str, sign: str, value: str) -> None:
    assert not _hidden(f"{name}:{sign}{value}")


@pytest.mark.parametrize("value", ["inset(100%)", "inset(100% 0 0 0)", "inset( 100% )"])
def test_the_clip_path_the_first_release_hid_is_still_hidden(value: str) -> None:
    assert _hidden(f"clip-path:{value}")


@pytest.mark.parametrize(
    ("overflow", "dimension", "size"),
    list(
        itertools.product(
            ["hidden", "clip", "hidden visible", "scroll", "auto"],
            ["height", "width", "max-height", "max-width"],
            ["0", "0px", "0%", "-1px", "0.5px", "calc(0px)", "min(0px, 1px)", "0e0"],
        )
    ),
)
def test_a_clipped_empty_box_the_first_release_hid_is_still_hidden(
    overflow: str, dimension: str, size: str
) -> None:
    assert _hidden(f"overflow:{overflow};{dimension}:{size}")


def _gone(markup: str) -> bool:
    result = html_to_text(f"<p>a</p>{markup}")
    assert (CANARY not in result.text) == (NOTE_HIDDEN in result.notes), markup
    return CANARY not in result.text


def _styled(css: str, tag: str = "span") -> str:
    return f'<{tag} style="{css}">{CANARY}</{tag}>'


TAGS = ["span", "div", "p", "b", "td"]
HIDING_DECLARATIONS = [
    "display:none",
    "display : none",
    "DISPLAY:NONE",
    "display:none !important",
    "color:red;display:none",
    "visibility:hidden",
    "visibility:collapse",
    "VISIBILITY: Hidden",
    "mso-hide:all",
    "color:transparent",
    *(f"font-size:{size}" for size in ["0", "0px", "0pt", "0em", "0%", "1px", "1pt", "0.5px"]),
    *(f"opacity:{value}" for value in ["0", "0.0", "-1", "0%", "0e0"]),
    "color:#fff",
    "color:#ffffff",
    "color:white",
    "color:rgb(255,255,255)",
    "background:#fff;color:#fff",
    "background-color:red;color:red",
    "background:#000;color:#000000",
    "background-color:rgb(1,2,3);color:rgb(1,2,3)",
]
SHOWING_DECLARATIONS = [
    "display:block",
    "display:inline",
    "visibility:visible",
    "mso-hide:none",
    "color:red",
    "font-size:12px",
    "font-size:2px",
    "font-size:1em",
    "font-size:100%",
    "opacity:1",
    "opacity:0.5",
    "opacity:50%",
    "color:black",
    "color:#000",
    "background:#000;color:#fff",
    "background:#fff;color:#000",
    "background-color:red;color:yellow",
    "background:#fff;color:#eee",
    "background:#000;color:#1a1a1a",
    "opacity:0.06",
]
# Text the first release kept, too faint to read on its backdrop (#310).
FAINT_DECLARATIONS = [
    "background:#fff;color:#fefefe",
    "background:#fff;color:#f5f5f5",
    "background:#000;color:#111",
    "color:rgb(0 0 0 / 1%)",
    "color:#0000000d",
    "opacity:0.05",
    "opacity:5%",
    "filter:opacity(5%)",
]


@pytest.mark.parametrize(("tag", "css"), list(itertools.product(TAGS, HIDING_DECLARATIONS)))
def test_a_non_offset_hiding_declaration_the_first_release_hid_is_still_hidden(
    tag: str, css: str
) -> None:
    assert _gone(_styled(css, tag))


@pytest.mark.parametrize(("tag", "css"), list(itertools.product(TAGS, SHOWING_DECLARATIONS)))
def test_the_near_miss_of_a_non_offset_hiding_declaration_is_shown(tag: str, css: str) -> None:
    assert not _gone(_styled(css, tag))


@pytest.mark.parametrize(("tag", "css"), list(itertools.product(TAGS, FAINT_DECLARATIONS)))
def test_text_too_faint_to_read_is_hidden(tag: str, css: str) -> None:
    assert _gone(_styled(css, tag))


@pytest.mark.parametrize("tag", TAGS)
def test_the_hidden_attribute_still_hides(tag: str) -> None:
    assert _gone(f"<{tag} hidden>{CANARY}</{tag}>")
    assert _gone(f'<{tag} hidden="">{CANARY}</{tag}>')
    assert not _gone(f"<{tag}>{CANARY}</{tag}>")


@pytest.mark.parametrize(
    "tag", ["template", "iframe", "object", "embed", "applet", "canvas", "noembed"]
)
def test_an_element_that_is_never_shown_still_hides_its_content(tag: str) -> None:
    assert _gone(f"<{tag}>{CANARY}</{tag}>")


@pytest.mark.parametrize(
    "markup",
    [
        '<span bgcolor="#fff" style="color:#fff">{c}</span>',
        '<div style="background:#123456"><span style="color:#123456">{c}</span></div>',
        '<table bgcolor="red"><tr><td style="color:red">{c}</td></tr></table>',
        '<font color="#ffffff">{c}</font>',
        '<font color="white">{c}</font>',
    ],
)
def test_text_in_the_background_colour_still_hides(markup: str) -> None:
    assert _gone(markup.format(c=CANARY))


@pytest.mark.parametrize(
    "markup",
    [
        '<div style="background:#000"><span style="color:#fff">{c}</span></div>',
        '<table bgcolor="red"><tr><td style="color:yellow">{c}</td></tr></table>',
        '<font color="red">{c}</font>',
    ],
)
def test_text_that_contrasts_with_its_background_is_shown(markup: str) -> None:
    assert not _gone(markup.format(c=CANARY))


@pytest.mark.parametrize(
    "rule",
    [
        ".x{display:none}",
        ".x{visibility:hidden}",
        ".x{opacity:0}",
        ".x{font-size:0}",
        ".x{color:transparent}",
        ".x{mso-hide:all}",
        "#y{display:none}",
        "span{display:none}",
    ],
)
def test_a_simple_stylesheet_rule_that_hides_still_hides(rule: str) -> None:
    assert _gone(f'<style>{rule}</style><span class="x" id="y">{CANARY}</span>')


@pytest.mark.parametrize(
    "rule", [".x{display:block}", ".other{display:none}", "#other{display:none}", "b{display:none}"]
)
def test_a_stylesheet_rule_that_does_not_apply_shows(rule: str) -> None:
    assert not _gone(f'<style>{rule}</style><span class="x" id="y">{CANARY}</span>')


@pytest.mark.parametrize(
    "markup",
    [
        "<script>var a = '{c}'</script>",
        "<style>.a::after{{content:'{c}'}}</style>",
        "<head><title>{c}</title></head>",
        "<!-- {c} -->",
    ],
)
def test_structural_content_is_still_removed(markup: str) -> None:
    result = html_to_text(f"<p>a</p>{markup.format(c=CANARY)}")
    assert CANARY not in result.text
