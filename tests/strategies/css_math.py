"""Typed ``calc()`` trees over lengths and numbers, with a single-precision reference.

An engine that computes in single precision turns a number past ``F32_MAX`` into an infinity,
and an infinity times zero or over itself into NaN, which a font size draws as zero.
"""

from __future__ import annotations

import math
from typing import Any

from hypothesis import strategies as st

F32_MAX = 3.4028234663852886e38
F32_FLUSHED = 7.006492321624085e-46  # half the least subnormal: below it a number is zero
UNKNOWN_SIZES = (0.0, 1.0, 1e3, 1e6, -1e3)
MAGNITUDES = (
    *(0, 1, 2, 20, 1e15, 1e20, 1e29, 1e30, 1e31, 1e38, 1e39, 1e40, 1e308),
    *(1e-20, 1e-29, 1e-30, 1e-31, 1e-40, 1e-46, 1e-300),
)

Node = tuple[Any, ...]


def f32(x: float) -> float:
    if abs(x) > F32_MAX:
        return math.copysign(math.inf, x)
    return 0.0 if abs(x) < F32_FLUSHED else x


def _number(x: float) -> str:
    return f"{x:g}"


def render(node: Node) -> str:
    kind = node[0]
    if kind == "lit":
        return _number(node[1]) + str(node[2])
    if kind == "sum":
        return f"({render(node[1])} {node[2]} {render(node[3])})"
    if kind == "mul":
        return f"({render(node[1])}*{render(node[2])})"
    if kind == "div":
        return f"({render(node[1])}/{render(node[2])})"
    return f"{node[1]}({','.join(render(a) for a in node[2])})"


def evaluate(node: Node, unknown: float, em: float = 16.0) -> float:
    kind = node[0]
    if kind == "lit":
        return f32(node[1] * {"vw": unknown, "em": em}.get(node[2], 1.0))
    if kind == "sum":
        a, b = evaluate(node[1], unknown, em), evaluate(node[3], unknown, em)
        return f32(a + b if node[2] == "+" else a - b)
    if kind == "mul":
        return f32(evaluate(node[1], unknown, em) * evaluate(node[2], unknown, em))
    if kind == "div":
        a, b = evaluate(node[1], unknown, em), evaluate(node[2], unknown, em)
        if b == 0:
            return math.nan if a == 0 or math.isnan(a) else math.copysign(math.inf, a)
        return f32(a / b)
    values = [evaluate(a, unknown, em) for a in node[2]]
    if any(math.isnan(v) for v in values):
        return math.nan
    if node[1] == "clamp":
        low, value, high = values
        return max(low, min(value, high))
    return (min if node[1] == "min" else max)(values)


def overflows(node: Node, em: float = 16.0) -> bool:
    """Whether a single-precision engine reads NaN for some size of the unknown unit."""
    return any(math.isnan(evaluate(node, size, em)) for size in UNKNOWN_SIZES)


def lengths(units: tuple[str, ...] = ("px", "vw")) -> st.SearchStrategy[Node]:
    amount = st.sampled_from(MAGNITUDES)
    factor = _numbers()
    leaf = st.builds(lambda n, u: ("lit", n, u), amount, st.sampled_from(units))

    def extend(inner: st.SearchStrategy[Node]) -> st.SearchStrategy[Node]:
        return st.one_of(
            st.builds(lambda a, op, b: ("sum", a, op, b), inner, st.sampled_from("+-"), inner),
            st.builds(lambda a, f: ("mul", a, f), inner, factor),
            st.builds(lambda a, f: ("mul", f, a), inner, factor),
            st.builds(lambda a, f: ("div", a, f), inner, factor),
            st.builds(
                lambda name, args: ("fn", name, tuple(args)),
                st.sampled_from(("min", "max")),
                st.lists(inner, min_size=2, max_size=3),
            ),
            st.builds(
                lambda args: ("fn", "clamp", tuple(args)), st.lists(inner, min_size=3, max_size=3)
            ),
        )

    return st.recursive(leaf, extend, max_leaves=8)


def _numbers() -> st.SearchStrategy[Node]:
    leaf = st.builds(lambda n: ("lit", n, ""), st.sampled_from(MAGNITUDES))

    def extend(inner: st.SearchStrategy[Node]) -> st.SearchStrategy[Node]:
        return st.one_of(
            st.builds(lambda a, op, b: ("sum", a, op, b), inner, st.sampled_from("+-"), inner),
            st.builds(lambda a, b: ("mul", a, b), inner, inner),
            st.builds(lambda a, b: ("div", a, b), inner, inner),
            st.builds(
                lambda name, args: ("fn", name, tuple(args)),
                st.sampled_from(("min", "max")),
                st.lists(inner, min_size=2, max_size=3),
            ),
        )

    return st.recursive(leaf, extend, max_leaves=4)
