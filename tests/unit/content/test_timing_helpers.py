import time
from collections.abc import Callable

import pytest

from tests.unit.content.timing import assert_costs_at_most, assert_scales_linearly, cpu_budget

VAR = "MAILFERRET_SKIP_TIMING_ASSERTIONS"


def _busy(seconds: float = 0.02) -> None:
    end = time.thread_time() + seconds
    while time.thread_time() < end:
        pass


def _overrun() -> None:
    with cpu_budget(0.001):
        _busy()


def _costly() -> None:
    assert_costs_at_most(lambda: _busy(0.1), lambda: None, 1.0)


def _fails_without_skipping(run: Callable[[], None]) -> None:
    """``Skipped`` is a BaseException: turn it into a failure where no skip is expected."""
    try:
        run()
    except pytest.skip.Exception:
        pytest.fail("skipped where the assertion should have run")
    except AssertionError:
        return
    pytest.fail("the over-budget body did not fail")


def test_an_overrun_fails_when_the_skip_variable_is_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(VAR, raising=False)
    _fails_without_skipping(_overrun)
    _fails_without_skipping(_costly)


def test_the_variable_set_to_1_runs_the_body_and_skips_only_the_comparison(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(VAR, "1")
    ran: list[int] = []

    def budget() -> None:
        with cpu_budget(0.001):
            ran.append(1)
            _busy()

    def costs() -> None:
        assert_costs_at_most(lambda: (ran.append(2), _busy(0.1)), lambda: ran.append(3), 1.0)

    for run in (budget, costs):
        try:
            run()
        except pytest.skip.Exception:
            pytest.fail("skipped where only the comparison should be skipped")
    assert 1 in ran and 2 in ran and 3 in ran


@pytest.mark.parametrize("value", ["0", "true", "", "2"])
def test_other_values_do_not_skip(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv(VAR, value)
    _fails_without_skipping(_overrun)
    _fails_without_skipping(_costly)


def test_linearity_still_runs_when_timing_assertions_are_skipped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(VAR, "1")
    assert_scales_linearly(lambda n: sum(range(n)), 100_000, 200_000)
    with pytest.raises(AssertionError):
        assert_scales_linearly(lambda n: _busy(0.001 * n * n), 5, 20, slack=1.0)
