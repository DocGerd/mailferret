"""Font-size math that a single-precision engine overflows to NaN draws at zero (T-04, #361)."""

from __future__ import annotations

import pytest
from hypothesis import HealthCheck, given, settings

from mailferret.content.css import Flag, evaluate, parse_declarations
from mailferret.content.html import html_to_text
from tests.fixtures import corpus
from tests.strategies.css_math import lengths, overflows, render


def _tiny(value: str) -> Flag | None:
    return evaluate(parse_declarations(f"font-size:{value}")[0]).tiny


def _shown(value: str) -> bool:
    html = f'<p style="font-size:{value}">{corpus.CANARY}</p>'
    return corpus.CANARY in html_to_text(html).text


OVERFLOWING = (
    # exact only: past what single precision holds, whatever a double would give
    "calc(1e39px*0 + 20px)",
    "calc(0*1e39px + 20px)",
    "calc(1e308px*0 + 20px)",
    "calc(1e39px/1e39*20px)",
    "calc(1e20*1e20*0px + 20px)",
    "calc(1e15px*1e15*1e15*0 + 20px)",
    "calc(7e29px + 7e29px - 1.4e30px + 20px)",
    "min(1e39px*0 + 20px, 24px)",
    "clamp(16px,calc(1e39px*0 + 20px),24px)",
    "clamp(16px,calc(1e31px*0 + 20px),24px)",
    # a bound carried across an unknown size, then a factor
    "clamp(16px,calc((1vw + 1e30px)*1e30*0),24px)",
    "clamp(16px,calc((1vw - 1e30px)*1e30*0 + 20px),24px)",
    "clamp(16px,calc((1e30px + 1vw)*1e8*1e8*0),24px)",
    "clamp(16px,calc(max(1vw,1e30px)*1e30*0 + 20px),24px)",
    "clamp(16px,calc(min(1vw,1e30px)*1e30*0),24px)",
    "clamp(16px,calc(clamp(1e30px,1vw,1e30px)*1e30*0),24px)",
    "clamp(16px,calc((1vw*1e15 + 1e15px)*1e15*0 + 20px),24px)",
    "clamp(16px,calc(1vw*1e15*1e15*1e15*0 + 20px),24px)",
    # a number a single-precision engine flushes to zero, then a divisor
    "calc(0px/1e-46 + 20px)",
    "calc(1e-25px*1e-25/(1e-25*1e-25)*20)",
    "clamp(16px,calc(0px/(1/1e29/1e29) + 20px),24px)",
    "calc(20px/1e-31*0 + 20px)",
    # a quotient by zero of a size that is a bound, not exact
    "clamp(16px,calc(min(2vw,20px)/0),24px)",
    "clamp(16px,calc(min(2vw,0px)/0*0 + 20px),24px)",
)
SAFE = (
    "calc(1e29px*0 + 20px)",
    "calc(0*1e29px + 20px)",
    "calc(1e15px*1e15*0 + 20px)",
    "calc(1e15px*1e14*0 + 20px)",
    "calc(7e29px + 2e29px + 20px)",
    "clamp(16px,calc(1e29px*0 + 20px),24px)",
    "clamp(16px,calc((1vw + 1e15px)*1e14*0 + 20px),24px)",
    "clamp(16px,calc(max(1vw,1e29px)*1*0 + 20px),24px)",
    "clamp(16px,calc((1vw + 1e29px)*1*0 + 20px),24px)",
    "clamp(16px,calc(1vw*1e14*1e14*0 + 20px),24px)",
    "clamp(16px,calc(1vw + 1e29px),24px)",
    "clamp(16px,calc(min(2vw,20px)/2),24px)",
    "calc(0px/1e-30 + 20px)",
    "calc(20px/1e29*1e29 + 20px)",
)


@pytest.mark.parametrize("value", OVERFLOWING)
def test_an_overflowing_form_hides(value: str) -> None:
    assert _tiny(value) is Flag.ON
    assert not _shown(value)


@pytest.mark.parametrize("value", SAFE)
def test_the_twin_below_the_bound_is_read_as_before(value: str) -> None:
    assert _tiny(value) is Flag.INHERIT
    assert _shown(value)


@pytest.mark.parametrize(
    "value",
    (
        "calc(20px*1px)",
        "calc(20px/1px)",
        "calc(16px + 4)",
        "calc(20px*1px*0 + 20px)",
        "calc(20px + 1foo)",
    ),
)
def test_a_form_a_browser_rejects_hides_alone(value: str) -> None:
    assert _tiny(value) is Flag.ON


@pytest.mark.parametrize(
    ("value", "expected"),
    (
        ("clamp(16px,calc(1vw + 8px),24px)", Flag.INHERIT),
        ("clamp(12pt,calc(1vw + 8px),18pt)", Flag.INHERIT),
        ("clamp(16px,2vw,32px)", Flag.INHERIT),
        ("calc(1.5*20px)", Flag.INHERIT),
        ("min(20px,24px)", Flag.INHERIT),
        ("clamp(1rem,2.5vw,2rem)", Flag.ON),
        ("calc(100% - 4px)", Flag.ON),
        ("min(5vw,24px)", Flag.ON),
    ),
)
def test_a_form_a_browser_accepts_keeps_its_reading(value: str, expected: Flag) -> None:
    assert _tiny(value) is expected


@settings(max_examples=400, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(lengths())
def test_no_form_a_single_precision_engine_overflows_is_read(tree: tuple[object, ...]) -> None:
    if overflows(tree):
        assert _tiny(f"clamp(16px,calc({render(tree)}),24px)") is Flag.ON
