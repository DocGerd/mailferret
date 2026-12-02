"""CPU-time checks for in-process algorithmic work.

``time.thread_time`` counts only the measuring thread's CPU time, so a loaded machine does not
stretch it the way it stretches wall-clock time. Linearity is checked against a baseline measured
in the same run: a quadratic algorithm takes about ``factor`` times longer than a linear one for
the same growth, on any runner. Absolute budgets (``cpu_budget``) and cost ratios
(``assert_costs_at_most``) are skipped when ``MAILFERRET_SKIP_TIMING_ASSERTIONS`` is ``1``, as
under a coverage tracer.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager

_FLOOR = 0.05  # seconds: below this the baseline is mostly noise


def _skip_if_traced() -> None:
    if os.environ.get("MAILFERRET_SKIP_TIMING_ASSERTIONS") == "1":
        import pytest  # the tooling job runs without pytest

        pytest.skip("absolute CPU timing is not meaningful under a tracer")


@contextmanager
def cpu_budget(limit: float, label: object = "") -> Iterator[None]:
    """Fail if the body uses more than ``limit`` seconds of this thread's CPU time."""
    _skip_if_traced()
    started = time.thread_time()
    yield
    used = time.thread_time() - started
    assert used < limit, (label, used, limit)


def _best(run: Callable[[], object], runs: int = 3) -> float:
    best = float("inf")
    for _ in range(runs):
        started = time.thread_time()
        run()
        best = min(best, time.thread_time() - started)
    return best


def assert_scales_linearly(
    work: Callable[[int], object], small: int, large: int, slack: float = 3.0
) -> None:
    """Fail if ``work(large)`` takes much more than ``large / small`` times ``work(small)``."""
    factor = large / small
    baseline = _best(lambda: work(small))
    elapsed = _best(lambda: work(large))
    assert elapsed < slack * factor * max(baseline, _FLOOR), (small, large, baseline, elapsed)


def assert_costs_at_most(
    work: Callable[[], object], reference: Callable[[], object], factor: float
) -> None:
    """Fail if ``work`` takes more than ``factor`` times as long as ``reference``, which does one
    linear pass over the same input."""
    _skip_if_traced()
    baseline = _best(reference)
    elapsed = _best(work)
    assert elapsed < factor * max(baseline, _FLOOR), (factor, baseline, elapsed)
