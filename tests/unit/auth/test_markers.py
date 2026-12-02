"""T-16: the persistent and time-boxed markers (claims, expiry, fail-closed reads, races)."""

from __future__ import annotations

import contextlib
import json
import multiprocessing
import os
import stat
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from mailferret.auth import (
    AttemptNotRecorded,
    AuthFailed,
    AuthMarkers,
    LoginPaused,
    attempt_path,
    rejection_path,
)
from mailferret.auth.markers import Attempt, Held
from mailferret.credentials import EntryKey
from mailferret.limits import FLOORS, MAX_GENERATION
from tests.unit.auth.conftest import key_for

PAUSE_SECONDS = FLOORS["auth_pause_seconds"]
USER = key_for().username
GATE_SECONDS = 15
RESULT_SECONDS = 25


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


def _stamp(**fields: object) -> bytes:
    return json.dumps({"username": USER, "nonce": "n", "ended": False, **fields}).encode()


def test_no_marker_means_not_blocked(tmp_path: Path) -> None:
    assert AuthMarkers(tmp_path / "data").blocked(key_for()) is None


def test_a_rejection_persists_for_every_process_and_never_expires(tmp_path: Path) -> None:
    clock = Clock()
    AuthMarkers(tmp_path / "data", clock).record_rejected(key_for())
    clock.now += 10 * PAUSE_SECONDS
    assert AuthMarkers(tmp_path / "data", clock).blocked(key_for()) == "rejected"


def test_an_attempt_blocks_for_the_time_box_only(tmp_path: Path) -> None:
    clock = Clock()
    AuthMarkers(tmp_path / "data", clock).begin_attempt(key_for())
    other = AuthMarkers(tmp_path / "data", clock)
    assert other.blocked(key_for()) == "indeterminate"
    clock.now += PAUSE_SECONDS - 1
    assert other.blocked(key_for()) == "indeterminate"
    clock.now += 1
    assert other.blocked(key_for()) is None


def test_a_marker_is_per_login_and_host(tmp_path: Path) -> None:
    markers = AuthMarkers(tmp_path / "data")
    markers.record_rejected(key_for())
    markers.begin_attempt(key_for("other@example.com"))
    assert markers.blocked(key_for("third@example.com")) is None


def test_the_file_names_are_hashed_and_hold_no_secret(tmp_path: Path) -> None:
    data = tmp_path / "data"
    markers = AuthMarkers(data)
    attempt = markers.begin_attempt(key_for())
    markers.record_rejected(key_for())
    names = sorted(p.name for p in data.iterdir())
    assert names == sorted(
        [rejection_path(data, key_for()).name, attempt_path(data, key_for(), 1).name]
    )
    assert not any("user" in name for name in names)
    assert json.loads(rejection_path(data, key_for()).read_bytes())["username"] == USER
    assert attempt.generation == 1


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX modes")
def test_the_files_are_private(tmp_path: Path) -> None:
    data = tmp_path / "data"
    markers = AuthMarkers(data)
    markers.begin_attempt(key_for())
    markers.record_rejected(key_for())
    for path in (rejection_path(data, key_for()), attempt_path(data, key_for(), 1)):
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


CORRUPT = [
    b"",
    b"not json",
    b"[1, 2]",
    b'{"username": "someone@else", "at": 1}',
    b'{"username": "' + USER.encode() + b'"}',
    b'{"username": "' + USER.encode() + b'", "at": "x"}',
    b'{"username": "' + USER.encode() + b'", "at": NaN}',
    b'{"username": "' + USER.encode() + b'", "at": Infinity}',
    b'{"username": "' + USER.encode() + b'", "at": -Infinity}',
    b'{"username": "' + USER.encode() + b'", "at": 1e308}',
    b'{"username": "' + USER.encode() + b'", "at": -5}',
    b'{"username": "' + USER.encode() + b'", "at": true}',
    b"[" * 4000,
    b"x" * 5000,
]


@pytest.mark.parametrize("content", CORRUPT)
def test_an_unreadable_or_corrupt_attempt_file_counts_as_a_rejection(
    tmp_path: Path, content: bytes
) -> None:
    data = tmp_path / "data"
    data.mkdir()
    attempt_path(data, key_for(), 1).write_bytes(content)
    assert AuthMarkers(data).blocked(key_for()) == "rejected"
    with pytest.raises(AuthFailed):
        AuthMarkers(data).begin_attempt(key_for())


def test_a_corrupt_rejection_file_counts_as_a_rejection(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    rejection_path(data, key_for()).write_bytes(b"garbage")
    assert AuthMarkers(data).blocked(key_for()) == "rejected"


def test_an_oddly_named_attempt_file_counts_as_a_rejection(tmp_path: Path) -> None:
    data = tmp_path / "data"
    AuthMarkers(data).begin_attempt(key_for())
    odd = attempt_path(data, key_for(), 1).with_name(
        attempt_path(data, key_for(), 1).name.replace(".1.", ".x.")
    )
    odd.write_bytes(b"{}")
    assert AuthMarkers(data).blocked(key_for()) == "rejected"


@pytest.mark.parametrize(
    "middle", ["0001", "01", "+1", " 1", "1 ", "٢", "1000000000000", "1" + "0" * 20]
)
def test_a_non_canonical_generation_name_blocks_and_no_second_claim_wins(
    tmp_path: Path, middle: str
) -> None:
    data = tmp_path / "data"
    AuthMarkers(data).begin_attempt(key_for())
    canonical = attempt_path(data, key_for(), 1)
    odd = canonical.with_name(canonical.name.replace(".1.", f".{middle}."))
    odd.write_bytes(_stamp(at=1.0))
    other = AuthMarkers(data)
    assert other.blocked(key_for()) == "rejected"
    with pytest.raises(AuthFailed):
        other.begin_attempt(key_for())


def test_a_rejection_that_cannot_be_written_still_blocks_this_process(tmp_path: Path) -> None:
    blocker = tmp_path / "data"
    blocker.write_bytes(b"a file where the directory should be")
    markers = AuthMarkers(blocker)
    assert markers.record_rejected(key_for()) is False
    assert markers.blocked(key_for()) == "rejected"
    with pytest.raises(AuthFailed):
        markers.begin_attempt(key_for())


def test_an_attempt_that_cannot_be_recorded_is_refused(tmp_path: Path) -> None:
    blocker = tmp_path / "data"
    blocker.write_bytes(b"a file where the directory should be")
    with pytest.raises(AttemptNotRecorded):
        AuthMarkers(blocker).begin_attempt(key_for())
    assert AuthMarkers(blocker).blocked(key_for()) is None


def test_an_attempt_blocks_every_process_until_it_is_ended_or_expires(tmp_path: Path) -> None:
    clock = Clock()
    data = tmp_path / "data"
    attempt = AuthMarkers(data, clock).begin_attempt(key_for())
    other = AuthMarkers(data, clock)
    assert other.blocked(key_for()) == "indeterminate"
    with pytest.raises(LoginPaused):
        other.begin_attempt(key_for())
    other.end_attempt(attempt)
    assert AuthMarkers(data, clock).blocked(key_for()) is None
    second = other.begin_attempt(key_for())
    assert second.generation == 2
    clock.now += PAUSE_SECONDS
    assert AuthMarkers(data, clock).blocked(key_for()) is None


def test_a_restamp_restarts_the_pause(tmp_path: Path) -> None:
    clock = Clock()
    markers = AuthMarkers(tmp_path / "data", clock)
    attempt = markers.begin_attempt(key_for())
    clock.now += PAUSE_SECONDS - 1
    markers.restamp(attempt)
    clock.now += PAUSE_SECONDS - 1
    assert markers.blocked(key_for()) == "indeterminate"


def test_ending_an_attempt_never_removes_a_rejection(tmp_path: Path) -> None:
    markers = AuthMarkers(tmp_path / "data")
    attempt = markers.begin_attempt(key_for())
    markers.record_rejected(key_for())
    markers.end_attempt(attempt)
    assert AuthMarkers(tmp_path / "data").blocked(key_for()) == "rejected"


def test_a_stamp_in_the_future_stays_in_force_until_it_ages_out(tmp_path: Path) -> None:
    clock = Clock()
    data = tmp_path / "data"
    AuthMarkers(data, clock).begin_attempt(key_for())
    clock.now -= 10_000
    markers = AuthMarkers(data, clock)
    assert markers.blocked(key_for()) == "indeterminate"
    clock.now += 10_000 + PAUSE_SECONDS - 1
    assert markers.blocked(key_for()) == "indeterminate"
    clock.now += 1
    assert markers.blocked(key_for()) is None


def test_the_pause_can_be_raised_but_never_lowered(tmp_path: Path) -> None:
    clock = Clock()
    data = tmp_path / "data"
    AuthMarkers(data, clock).begin_attempt(key_for())
    clock.now += 5
    assert AuthMarkers(data, clock, pause_seconds=1).blocked(key_for()) == "indeterminate"
    assert AuthMarkers(data, clock, pause_seconds=0).blocked(key_for()) == "indeterminate"
    clock.now += PAUSE_SECONDS
    assert AuthMarkers(data, clock, pause_seconds=1).blocked(key_for()) is None
    assert AuthMarkers(data, clock, pause_seconds=PAUSE_SECONDS + 60).blocked(key_for())


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX FIFOs")
@pytest.mark.parametrize("kind", ["rejected", "attempt"])
def test_a_planted_fifo_neither_hangs_nor_unblocks(tmp_path: Path, kind: str) -> None:
    data = tmp_path / "data"
    data.mkdir()
    path = (
        rejection_path(data, key_for()) if kind == "rejected" else attempt_path(data, key_for(), 1)
    )
    os.mkfifo(path)
    assert AuthMarkers(data).blocked(key_for()) == "rejected"


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX FIFOs")
def test_a_fifo_that_reads_as_a_released_attempt_still_blocks(tmp_path: Path) -> None:
    """Only the regular-file check refuses it: its content alone would say the account is free."""
    data = tmp_path / "data"
    data.mkdir()
    path = attempt_path(data, key_for(), 1)
    os.mkfifo(path)
    fd = os.open(path, os.O_RDWR)
    try:
        os.write(fd, _stamp(ended=True))
        assert AuthMarkers(data).blocked(key_for()) == "rejected"
    finally:
        os.close(fd)


def test_clear_removes_both_kinds(tmp_path: Path) -> None:
    clock = Clock()
    data = tmp_path / "data"
    markers = AuthMarkers(data, clock)
    markers.begin_attempt(key_for())
    markers.record_rejected(key_for())
    clock.now += PAUSE_SECONDS
    markers.clear(key_for())
    assert AuthMarkers(data, clock).blocked(key_for()) is None
    assert [p.name for p in data.iterdir()] == [attempt_path(data, key_for(), 1).name]
    markers.clear(key_for())


def test_clear_keeps_an_attempt_in_flight(tmp_path: Path) -> None:
    clock = Clock()
    data = tmp_path / "data"
    attempt = AuthMarkers(data, clock).begin_attempt(key_for())
    markers = AuthMarkers(data, clock)
    markers.record_rejected(key_for())
    markers.clear(key_for())
    assert not rejection_path(data, key_for()).exists()
    assert attempt_path(data, key_for(), attempt.generation).exists()
    assert markers.blocked(key_for()) == "indeterminate"
    with pytest.raises(LoginPaused):
        markers.begin_attempt(key_for())


def test_clear_removes_an_attempt_once_it_has_ended_or_expired(tmp_path: Path) -> None:
    clock = Clock()
    data = tmp_path / "data"
    markers = AuthMarkers(data, clock)
    attempt = markers.begin_attempt(key_for())
    markers.clear(key_for())
    assert markers.blocked(key_for()) == "indeterminate"
    markers.end_attempt(attempt)
    markers.clear(key_for())
    assert markers.blocked(key_for()) is None
    second = markers.begin_attempt(key_for())
    assert second.generation == attempt.generation + 1
    clock.now += PAUSE_SECONDS
    markers.clear(key_for())
    assert markers.blocked(key_for()) is None
    assert [p.name for p in data.iterdir()] == [attempt_path(data, key_for(), 2).name]


def test_clear_never_deletes_an_attempt_claimed_after_its_snapshot(tmp_path: Path) -> None:
    clock = Clock()
    data = tmp_path / "data"

    class Racing(AuthMarkers):
        fired = False

        def _top(self, key: EntryKey) -> tuple[int, Held]:
            seen = super()._top(key)
            if not self.fired:
                self.fired = True
                self.claimed = AuthMarkers(data, clock).begin_attempt(key)
            return seen

    markers = Racing(data, clock)
    markers.clear(key_for())
    assert attempt_path(data, key_for(), markers.claimed.generation).exists()
    assert AuthMarkers(data, clock).blocked(key_for()) == "indeterminate"


def test_clear_decides_from_the_file_not_the_snapshot(tmp_path: Path) -> None:
    clock = Clock()
    data = tmp_path / "data"
    other = AuthMarkers(data, clock)
    attempt = other.begin_attempt(key_for())

    class Stale(AuthMarkers):
        def _top(self, key: EntryKey) -> tuple[int, Held]:
            return super()._top(key)[0], "free"

    other.restamp(attempt)
    Stale(data, clock).clear(key_for())
    assert attempt_path(data, key_for(), attempt.generation).exists()


def test_clear_releases_an_attempt_stamped_far_in_the_future(tmp_path: Path) -> None:
    clock = Clock()
    data = tmp_path / "data"
    data.mkdir()
    path = attempt_path(data, key_for(), 1)
    path.write_bytes(_stamp(at=clock.now + 10_000))
    markers = AuthMarkers(data, clock)
    assert markers.blocked(key_for()) == "indeterminate"
    markers.clear(key_for())
    assert markers.blocked(key_for()) is None
    assert markers.begin_attempt(key_for()).generation == 3


def test_clear_releases_a_malformed_attempt_and_keeps_its_number(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    attempt_path(data, key_for(), 1).write_bytes(b"{not json")
    markers = AuthMarkers(data)
    assert markers.blocked(key_for()) == "rejected"
    markers.clear(key_for())
    assert markers.blocked(key_for()) is None
    assert markers.begin_attempt(key_for()).generation == 3


def test_clear_cannot_release_a_top_whose_successor_would_reach_the_generation_bound(
    tmp_path: Path,
) -> None:
    data = tmp_path / "data"
    data.mkdir()
    top = MAX_GENERATION - 1
    attempt_path(data, key_for(), top).write_bytes(b"{not json")
    with pytest.raises(OSError, match="cannot release"):
        AuthMarkers(data).clear(key_for())


def test_clear_never_rewrites_a_half_written_claim(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    path = attempt_path(data, key_for(), 1)
    path.write_bytes(b"")
    markers = AuthMarkers(data)
    markers.clear(key_for())
    assert path.read_bytes() == b""
    assert markers.blocked(key_for()) is None
    assert markers.begin_attempt(key_for()).generation == 3


def test_clear_keeps_a_claim_whose_owner_finishes_writing_meanwhile(tmp_path: Path) -> None:
    clock = Clock()
    data = tmp_path / "data"
    data.mkdir()
    path = attempt_path(data, key_for(), 1)
    path.write_bytes(b"")

    class Racing(AuthMarkers):
        def _claim(self, key: EntryKey, generation: int, nonce: str, **kw: Any) -> Any:
            path.write_bytes(_stamp(at=clock.now))
            return super()._claim(key, generation, nonce, **kw)

    Racing(data, clock).clear(key_for())
    markers = AuthMarkers(data, clock)
    assert markers.blocked(key_for()) == "indeterminate"
    with pytest.raises(LoginPaused):
        markers.begin_attempt(key_for())


def test_clear_keeps_a_lower_generation_that_is_still_in_flight(tmp_path: Path) -> None:
    clock = Clock()
    data = tmp_path / "data"
    data.mkdir()
    lower = attempt_path(data, key_for(), 1)
    lower.write_bytes(_stamp(at=clock.now))
    attempt_path(data, key_for(), 2).write_bytes(_stamp(at=clock.now))
    AuthMarkers(data, clock).clear(key_for())
    assert lower.exists()
    assert AuthMarkers(data, clock).blocked(key_for()) == "indeterminate"


def test_a_restamp_under_a_released_top_still_holds_the_account(tmp_path: Path) -> None:
    clock = Clock()
    data = tmp_path / "data"
    data.mkdir()
    start = clock.now
    attempt_path(data, key_for(), 1).write_bytes(_stamp(at=start + 60))
    attempt_path(data, key_for(), 2).write_bytes(_stamp(at=start))
    clock.now = start + PAUSE_SECONDS + 10
    markers = AuthMarkers(data, clock)
    assert markers.blocked(key_for()) == "indeterminate"
    markers.clear(key_for())
    with pytest.raises(LoginPaused):
        markers.begin_attempt(key_for())
    clock.now = start + 60 + PAUSE_SECONDS
    assert markers.blocked(key_for()) is None


def test_clear_raises_when_the_top_generation_cannot_be_released(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = tmp_path / "data"
    data.mkdir()
    attempt_path(data, key_for(), 1).write_bytes(b"{not json")
    monkeypatch.setattr(AuthMarkers, "_claim", lambda self, *a, **k: "failed")
    with pytest.raises(OSError):
        AuthMarkers(data).clear(key_for())


def test_clear_keeps_an_attempt_stamped_slightly_ahead_of_the_clock(tmp_path: Path) -> None:
    clock = Clock()
    data = tmp_path / "data"
    data.mkdir()
    path = attempt_path(data, key_for(), 1)
    path.write_bytes(_stamp(at=clock.now + 5))
    markers = AuthMarkers(data, clock)
    markers.clear(key_for())
    assert path.exists()
    assert markers.blocked(key_for()) == "indeterminate"


def test_an_unwritten_rejection_wins_over_an_expired_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Clock()
    data = tmp_path / "data"
    markers = AuthMarkers(data, clock)
    markers.begin_attempt(key_for())
    clock.now += PAUSE_SECONDS
    assert markers.blocked(key_for()) is None

    def refuse(*args: object) -> None:
        raise OSError("read-only")

    monkeypatch.setattr(os, "replace", refuse)
    assert markers.record_rejected(key_for()) is False
    monkeypatch.undo()
    assert not rejection_path(data, key_for()).exists()
    assert markers.blocked(key_for()) == "rejected"


def test_a_later_attempt_never_replaces_a_rejection(tmp_path: Path) -> None:
    clock = Clock()
    data = tmp_path / "data"
    AuthMarkers(data, clock).record_rejected(key_for())
    with pytest.raises(AuthFailed):
        AuthMarkers(data, clock).begin_attempt(key_for())
    clock.now += 100 * PAUSE_SECONDS
    assert AuthMarkers(data, clock).blocked(key_for()) == "rejected"


# The claim is atomic: T-16 "never retry" across processes that race check and begin.


def test_a_second_claim_of_the_same_generation_loses(tmp_path: Path) -> None:
    markers = AuthMarkers(tmp_path / "data")
    assert markers._claim(key_for(), 1, "first") == "won"
    assert markers._claim(key_for(), 1, "second") == "exists"
    body = json.loads(attempt_path(tmp_path / "data", key_for(), 1).read_bytes())
    assert body["nonce"] == "first"


def _race(count: int, begin: object) -> list[object]:
    barrier = threading.Barrier(count)
    results: list[object] = []
    lock = threading.Lock()

    def run() -> None:
        barrier.wait()
        try:
            outcome: object = begin()  # type: ignore[operator]
        except LoginPaused as exc:
            outcome = exc
        with lock:
            results.append(outcome)

    threads = [threading.Thread(target=run) for _ in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    return results


@pytest.mark.parametrize("round_", range(10))
def test_of_racing_threads_exactly_one_claims_a_free_account(tmp_path: Path, round_: int) -> None:
    data = tmp_path / "data"
    results = _race(8, lambda: AuthMarkers(data).begin_attempt(key_for()))
    assert [type(r).__name__ for r in results].count("Attempt") == 1
    assert [type(r).__name__ for r in results].count("LoginPaused") == 7


class _SeesFreeTogether(AuthMarkers):
    """Every process reads the account as free before any of them claims it."""

    def __init__(self, data: Path, clock: Callable[[], float], gate: Any) -> None:
        super().__init__(data, clock)
        self._gate = gate

    def _top(self, key: EntryKey) -> tuple[int, Held]:
        top = super()._top(key)
        if self._gate is not None:
            gate, self._gate = self._gate, None
            gate.wait(GATE_SECONDS)
        return top


def _begin_in_process(data: Path, gate: Any, results: Any, now: float | None) -> None:
    clock = time.time if now is None else lambda: now
    markers = _SeesFreeTogether(data, clock, gate)
    try:
        markers.begin_attempt(key_for())
        outcome = "Attempt"
    except LoginPaused:
        outcome = "LoginPaused"
    results.put(outcome)


def _race_processes(data: Path, count: int, now: float | None = None) -> list[str]:
    ctx = multiprocessing.get_context("spawn")
    gate = ctx.Barrier(count)
    results = ctx.Queue()
    procs = [
        ctx.Process(target=_begin_in_process, args=(data, gate, results, now)) for _ in range(count)
    ]
    try:
        for proc in procs:
            proc.start()
        outcomes = [results.get(timeout=RESULT_SECONDS) for _ in procs]
        for proc in procs:
            proc.join(RESULT_SECONDS)
            assert proc.exitcode == 0
    finally:
        for proc in procs:
            if proc.is_alive():
                proc.terminate()
        for proc in procs:
            proc.join(5)
            if proc.is_alive():
                proc.kill()
                proc.join(5)
        results.close()
        results.cancel_join_thread()
    return outcomes


@pytest.mark.parametrize("round_", range(3))
def test_of_racing_os_processes_exactly_one_claims_a_free_account(
    tmp_path: Path, round_: int
) -> None:
    outcomes = _race_processes(tmp_path / "data", 6)
    assert sorted(outcomes) == ["Attempt"] + ["LoginPaused"] * 5


def test_an_expired_attempt_is_reclaimed_by_exactly_one_racing_os_process(tmp_path: Path) -> None:
    data = tmp_path / "data"
    clock = Clock()
    AuthMarkers(data, clock).begin_attempt(key_for())
    clock.now += PAUSE_SECONDS
    outcomes = _race_processes(data, 6, now=clock.now)
    assert sorted(outcomes) == ["Attempt"] + ["LoginPaused"] * 5
    assert AuthMarkers(data, clock).blocked(key_for()) == "indeterminate"


@pytest.mark.parametrize("round_", range(10))
def test_an_expired_attempt_is_reclaimed_by_exactly_one_racer(tmp_path: Path, round_: int) -> None:
    clock = Clock()
    data = tmp_path / "data"
    AuthMarkers(data, clock).begin_attempt(key_for())
    clock.now += PAUSE_SECONDS
    results = _race(8, lambda: AuthMarkers(data, clock).begin_attempt(key_for()))
    assert [type(r).__name__ for r in results].count("Attempt") == 1
    assert [type(r).__name__ for r in results].count("LoginPaused") == 7
    assert AuthMarkers(data, clock).blocked(key_for()) == "indeterminate"


def test_a_stale_view_cannot_take_a_held_account(tmp_path: Path) -> None:
    """Both racers saw the account free; the claim, not the view, decides."""
    data = tmp_path / "data"
    first = AuthMarkers(data).begin_attempt(key_for())

    class Stale(AuthMarkers):
        seen = False

        def _top(self, key: object) -> tuple[int, Held]:
            if not self.seen:
                self.seen = True
                return 0, "free"
            return super()._top(key)  # type: ignore[arg-type]

    with pytest.raises(LoginPaused):
        Stale(data).begin_attempt(key_for())
    assert first.generation == 1
    assert AuthMarkers(data).blocked(key_for()) == "indeterminate"


def test_a_claim_below_a_pruned_generation_is_given_back(tmp_path: Path) -> None:
    """A very stale racer lands on a name a later claim pruned: it must not hold the account."""
    clock = Clock()
    data = tmp_path / "data"
    AuthMarkers(data, clock).begin_attempt(key_for())
    clock.now += PAUSE_SECONDS
    second = AuthMarkers(data, clock).begin_attempt(key_for())
    assert second.generation == 2
    assert not attempt_path(data, key_for(), 1).exists()

    class Stale(AuthMarkers):
        seen = False

        def _top(self, key: object) -> tuple[int, Held]:
            if not self.seen:
                self.seen = True
                return 0, "free"
            return super()._top(key)  # type: ignore[arg-type]

    with pytest.raises(LoginPaused):
        Stale(data, clock).begin_attempt(key_for())
    assert AuthMarkers(data, clock).blocked(key_for()) == "indeterminate"
    body = json.loads(attempt_path(data, key_for(), 2).read_bytes())
    assert body["nonce"] == second.nonce and body["ended"] is False


def test_a_stale_view_across_a_clear_cannot_win_a_second_claim(tmp_path: Path) -> None:
    """A racer saw generation 1 free; a clear and a fresh claim land before its own claim."""
    clock = Clock()
    data = tmp_path / "data"
    markers = AuthMarkers(data, clock)
    markers.end_attempt(markers.begin_attempt(key_for()))
    winners: list[Attempt] = []

    class Stale(AuthMarkers):
        seen = False

        def _top(self, key: EntryKey) -> tuple[int, Held]:
            view = super()._top(key)
            if not self.seen:
                self.seen = True
                AuthMarkers(data, clock).clear(key)
                winners.append(AuthMarkers(data, clock).begin_attempt(key))
            return view

    with pytest.raises(LoginPaused):
        Stale(data, clock).begin_attempt(key_for())
    assert len(winners) == 1
    assert winners[0].generation > 1
    assert AuthMarkers(data, clock).blocked(key_for()) == "indeterminate"


def test_racers_with_a_stale_view_across_a_clear_give_exactly_one_winner(tmp_path: Path) -> None:
    """Every racer read generation 1 free; then a clear and a fresh claim land; then they claim."""
    clock = Clock()
    data = tmp_path / "data"
    markers = AuthMarkers(data, clock)
    markers.end_attempt(markers.begin_attempt(key_for()))
    racers = 4
    viewed = threading.Barrier(racers + 1)
    released = threading.Event()
    won: list[Attempt] = []

    class Stale(AuthMarkers):
        seen = False

        def _top(self, key: EntryKey) -> tuple[int, Held]:
            view = super()._top(key)
            if not self.seen:
                self.seen = True
                viewed.wait(GATE_SECONDS)
                released.wait(GATE_SECONDS)
            return view

    def race() -> None:
        with contextlib.suppress(LoginPaused):
            won.append(Stale(data, clock).begin_attempt(key_for()))

    threads = [threading.Thread(target=race) for _ in range(racers)]
    for thread in threads:
        thread.start()
    viewed.wait(GATE_SECONDS)
    AuthMarkers(data, clock).clear(key_for())
    won.append(AuthMarkers(data, clock).begin_attempt(key_for()))
    released.set()
    for thread in threads:
        thread.join(30)
    assert len(won) == 1


def test_a_generation_number_is_never_reused_after_a_clear(tmp_path: Path) -> None:
    clock = Clock()
    data = tmp_path / "data"
    markers = AuthMarkers(data, clock)
    first = markers.begin_attempt(key_for())
    markers.end_attempt(first)
    markers.clear(key_for())
    assert markers.begin_attempt(key_for()).generation > first.generation


def test_an_adopted_rejection_keeps_its_generation_against_a_stale_view(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Clock()
    data = tmp_path / "data"
    markers = AuthMarkers(data, clock)
    markers.end_attempt(markers.begin_attempt(key_for()))

    class Stale(AuthMarkers):
        seen = False

        def _top(self, key: EntryKey) -> tuple[int, Held]:
            view = super()._top(key)
            if not self.seen:
                self.seen = True
                owner = AuthMarkers(data, clock)
                attempt = owner.begin_attempt(key)
                monkeypatch.setattr(AuthMarkers, "_publish", lambda self, path, payload: False)
                assert owner.record_rejected(key, attempt)
                monkeypatch.undo()
                owner.end_attempt(attempt)
            return view

    with pytest.raises(AuthFailed):
        Stale(data, clock).begin_attempt(key_for())
    assert attempt_path(data, key_for(), 2).exists()


def test_an_adopted_rejection_without_hard_links_is_still_persisted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = tmp_path / "data"
    markers = AuthMarkers(data)
    attempt = markers.begin_attempt(key_for())
    monkeypatch.setattr(AuthMarkers, "_publish", lambda self, path, payload: False)
    monkeypatch.setattr(os, "link", lambda *args: (_ for _ in ()).throw(OSError("no links")))
    assert markers.record_rejected(key_for(), attempt) is True
    monkeypatch.undo()
    assert AuthMarkers(data).blocked(key_for()) == "rejected"


def test_a_claim_gives_back_when_a_rejection_lands_after_its_name_check(tmp_path: Path) -> None:
    data = tmp_path / "data"

    class Racing(AuthMarkers):
        calls = 0

        def _generations(self, key: EntryKey) -> tuple[list[int], bool]:
            found = super()._generations(key)
            self.calls += 1
            if self.calls == 2:
                AuthMarkers(data).record_rejected(key)
            return found

    with pytest.raises(AuthFailed):
        Racing(data).begin_attempt(key_for())
    assert AuthMarkers(data).blocked(key_for()) == "rejected"
    assert json.loads(attempt_path(data, key_for(), 1).read_bytes())["ended"] is True


def test_an_old_owner_never_ends_or_restamps_a_newer_attempt(tmp_path: Path) -> None:
    clock = Clock()
    data = tmp_path / "data"
    old = AuthMarkers(data, clock).begin_attempt(key_for())
    clock.now += PAUSE_SECONDS
    markers = AuthMarkers(data, clock)
    new = markers.begin_attempt(key_for())
    markers.end_attempt(old)
    markers.restamp(old)
    assert markers.blocked(key_for()) == "indeterminate"
    # even if the old owner's name were reused, a foreign nonce is left alone
    forged = type(old)(old.key, new.generation, old.nonce)
    markers.end_attempt(forged)
    assert markers.blocked(key_for()) == "indeterminate"
    markers.end_attempt(new)
    assert markers.blocked(key_for()) is None


def test_a_rejection_that_cannot_be_written_is_adopted_from_the_own_attempt_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A full disk takes no new file, but a hard link needs no space."""
    clock = Clock()
    data = tmp_path / "data"
    markers = AuthMarkers(data, clock)
    attempt = markers.begin_attempt(key_for())
    real = AuthMarkers._publish

    def full(self: AuthMarkers, path: Path, payload: bytes) -> bool:
        return False if path.name.startswith("auth-failed-") else real(self, path, payload)

    monkeypatch.setattr(AuthMarkers, "_publish", full)
    assert markers.record_rejected(key_for(), attempt) is True
    monkeypatch.undo()
    assert rejection_path(data, key_for()).exists()
    assert attempt_path(data, key_for(), 1).exists()
    markers.end_attempt(attempt)
    clock.now += 100 * PAUSE_SECONDS
    assert AuthMarkers(data, clock).blocked(key_for()) == "rejected"
    with pytest.raises(AuthFailed):
        AuthMarkers(data, clock).begin_attempt(key_for())


def test_a_foreign_attempt_file_is_never_adopted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Clock()
    data = tmp_path / "data"
    old = AuthMarkers(data, clock).begin_attempt(key_for())
    clock.now += PAUSE_SECONDS
    new = AuthMarkers(data, clock).begin_attempt(key_for())
    forged = type(old)(old.key, new.generation, old.nonce)
    monkeypatch.setattr(AuthMarkers, "_publish", lambda *args: False)
    markers = AuthMarkers(data, clock)
    assert markers.record_rejected(key_for(), forged) is False
    assert attempt_path(data, key_for(), new.generation).exists()
    assert not rejection_path(data, key_for()).exists()


def test_a_rejection_that_cannot_be_written_or_adopted_stays_in_memory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    markers = AuthMarkers(tmp_path / "data")
    attempt = markers.begin_attempt(key_for())
    monkeypatch.setattr(AuthMarkers, "_publish", lambda *args: False)
    monkeypatch.setattr(os, "link", lambda *args: (_ for _ in ()).throw(OSError("full")))
    monkeypatch.setattr(os, "replace", lambda *args: (_ for _ in ()).throw(OSError("full")))
    assert markers.record_rejected(key_for(), attempt) is False
    assert markers.blocked(key_for()) == "rejected"
