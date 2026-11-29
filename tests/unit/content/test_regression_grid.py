"""Everything the first C3 release hid stays hidden, and so does its mirror image.

The expected-hidden cases are written out from that release's rules: an offset of -1000 or
less in no unit, px, pt, em or rem on left, right, top, bottom, text-indent or margin-left,
or a constant math function that evaluates that low; ``inset(100%`` clip-path; and a clipped
box with a size of zero or less.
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
