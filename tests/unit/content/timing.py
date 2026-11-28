"""Linear-time checks that compare against a baseline measured in the same run.

A fixed wall-clock bound fails on a slow runner; a quadratic algorithm fails this check on any
runner, because it takes about ``factor`` times longer than a linear one for the same growth.
"""

from __future__ import annotations

import time
from collections.abc import Callable

_FLOOR = 0.05  # seconds: below this the baseline is mostly noise


def _best(work: Callable[[int], object], size: int, runs: int = 2) -> float:
    best = float("inf")
    for _ in range(runs):
        started = time.perf_counter()
        work(size)
        best = min(best, time.perf_counter() - started)
    return best


def assert_scales_linearly(
    work: Callable[[int], object], small: int, large: int, slack: float = 2.0
) -> None:
    """Fail if ``work(large)`` takes much more than ``large / small`` times ``work(small)``."""
    factor = large / small
    baseline = _best(work, small)
    elapsed = _best(work, large)
    assert elapsed < slack * factor * max(baseline, _FLOOR), (small, large, baseline, elapsed)
