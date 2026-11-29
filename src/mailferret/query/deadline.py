"""The `L-13` whole-call deadline as the query layer sees it (A§2.6)."""

from __future__ import annotations

import time
from collections.abc import Callable

from mailferret.limits import DEADLINE_MARGIN_MAX_SECONDS, Limits


class Deadline:
    """``near`` is true once less than a margin of the budget is left, so a scan stops short."""

    def __init__(
        self,
        seconds: float,
        clock: Callable[[], float] = time.monotonic,
        margin: float | None = None,
    ) -> None:
        self._clock = clock
        self._end = clock() + seconds
        self._margin = min(DEADLINE_MARGIN_MAX_SECONDS, seconds / 4) if margin is None else margin

    @classmethod
    def from_limits(cls, limits: Limits, clock: Callable[[], float] = time.monotonic) -> Deadline:
        return cls(limits.tool_deadline_seconds, clock)

    def near(self) -> bool:
        return self._end - self._clock() <= self._margin

    def remaining(self) -> float:
        """Seconds of the budget left, negative once it is spent."""
        return self._end - self._clock()
