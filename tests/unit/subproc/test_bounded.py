from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import types
from pathlib import Path
from typing import Any

import pytest

from mailferret.content import pdf_host
from mailferret.subproc import BoundedError, BoundedResult, JobObject, bounded, run_bounded
from tests.unit.credentials.helpers import py

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="POSIX sessions")

# The leader prints and exits; a detached descendant keeps the given fds open and records its pid.
HOLDER = (
    "import os, sys, time\n"
    "if os.fork() == 0:\n"
    "    os.setsid()\n"
    "    {close}\n"
    "    open(sys.argv[1], 'w').write(str(os.getpid()))\n"
    "    time.sleep(60)\n"
    "    os._exit(0)\n"
    "print('x', flush=True)\n"
    "os._exit(0)"
)
HOLDS_ALL = HOLDER.format(close="pass")
HOLDS_STDERR_ONLY = HOLDER.format(close="os.close(1)")


def run(code: str, tmp_path: Path, **kwargs: Any) -> BoundedResult:
    return run_bounded(
        py(code),
        env=dict(os.environ),
        cwd=tmp_path,
        deadline=kwargs.pop("deadline", 5.0),
        stdout_cap=kwargs.pop("stdout_cap", 1024),
        stderr_cap=kwargs.pop("stderr_cap", 1024),
        **kwargs,
    )


class _Spawns:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.procs: list[subprocess.Popen[bytes]] = []
        real = bounded._spawn

        def spy(*args: Any, **kwargs: Any) -> subprocess.Popen[bytes]:
            proc = real(*args, **kwargs)
            self.procs.append(proc)
            return proc

        monkeypatch.setattr(bounded, "_spawn", spy)

    def pipes_closed(self) -> bool:
        proc = self.procs[0]
        return all(p is None or p.closed for p in (proc.stdin, proc.stdout, proc.stderr))


def _kill_detached(pid_file: Path) -> None:
    if pid_file.exists() and pid_file.read_text():
        with contextlib.suppress(ProcessLookupError):
            os.kill(int(pid_file.read_text()), signal.SIGKILL)


def test_spawn_failure_is_an_opaque_error(tmp_path: Path) -> None:
    with pytest.raises(BoundedError) as info:
        run_bounded(
            ["/nonexistent/executable-for-test", "secret-arg"],
            env={},
            cwd=tmp_path,
            deadline=1,
            stdout_cap=1,
            stderr_cap=1,
        )
    assert info.value.args == ()
    assert info.value.__suppress_context__


def test_buffers_are_hidden_from_repr(tmp_path: Path) -> None:
    result = run("import sys; print('hunter2'); print('hunter3', file=sys.stderr)", tmp_path)
    assert result.stdout.strip() == b"hunter2"
    assert "hunter" not in repr(result)


@posix_only
def test_pipes_are_closed_at_the_return_when_a_reader_is_not_at_eof(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spawns = _Spawns(monkeypatch)
    pid_file = tmp_path / "escaped.pid"
    try:
        result = run_bounded(
            [*py(HOLDS_ALL), str(pid_file)],
            env=dict(os.environ),
            cwd=tmp_path,
            deadline=1.0,
            stdout_cap=64,
            stderr_cap=64,
            stdin_data=b"",
        )
        assert result.status == "timeout"
        assert spawns.pipes_closed()
    finally:
        _kill_detached(pid_file)


@posix_only
def test_pdf_host_closes_its_pipes_at_the_return_when_a_reader_is_not_at_eof(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spawns = _Spawns(monkeypatch)
    pid_file = Path(tempfile.gettempdir()) / f"mf-subproc-{os.getpid()}.pid"
    pid_file.unlink(missing_ok=True)
    try:
        result = pdf_host.run_bounded(
            [*py(HOLDS_ALL), str(pid_file)],
            b"data",
            deadline=1.0,
            memory_bytes=1 << 30,
            stdout_cap=1024,
        )
        assert result.status == "timeout"
        assert spawns.pipes_closed()
    finally:
        _kill_detached(pid_file)
        pid_file.unlink(missing_ok=True)


@posix_only
def test_a_stderr_not_at_eof_is_a_timeout_unless_optional(tmp_path: Path) -> None:
    pid_file = tmp_path / "holder.pid"
    argv = [*py(HOLDS_STDERR_ONLY), str(pid_file)]
    kwargs: dict[str, Any] = {
        "env": dict(os.environ),
        "cwd": tmp_path,
        "deadline": 1.0,
        "stdout_cap": 64,
        "stderr_cap": 64,
    }
    try:
        assert run_bounded(argv, **kwargs).status == "timeout"
        optional = run_bounded(argv, stderr_must_end=False, **kwargs)
        assert (optional.status, optional.stdout.strip()) == ("exited", b"x")
    finally:
        _kill_detached(pid_file)


@pytest.mark.skipif(not hasattr(os, "waitid"), reason="needs waitid")
def test_exit_is_detected_without_reaping_the_leader() -> None:
    proc = subprocess.Popen(py("pass"))  # noqa: S603
    try:
        deadline = time.monotonic() + 20
        while not bounded._has_exited(proc):
            assert time.monotonic() < deadline
            time.sleep(0.01)
        assert proc.returncode is None  # still unreaped: its process group id is still ours
    finally:
        proc.wait()


@pytest.mark.skipif(sys.platform == "win32", reason="job objects exist on Windows")
def test_no_job_object_off_windows() -> None:
    assert JobObject.create() is None
    assert JobObject.create(1 << 20) is None


class _Proc:
    def kill(self) -> None:
        pass


def test_a_missing_optional_job_is_reported_and_a_required_one_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(JobObject, "create", classmethod(lambda cls, memory=None: None))
    proc: Any = _Proc()
    assert bounded._attach_job(proc, 1, required=False) == (None, True)
    with pytest.raises(BoundedError):
        bounded._attach_job(proc, 1, required=True)


def test_a_failing_job_setup_never_leaves_the_child_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spawns = _Spawns(monkeypatch)

    def explode(cls: object, memory: int | None = None) -> None:
        raise OSError("job")

    monkeypatch.setattr(bounded, "_USE_JOB", True)
    monkeypatch.setattr(JobObject, "create", classmethod(explode))
    with pytest.raises(OSError, match="job"):
        run("import time; time.sleep(60)", tmp_path)
    assert spawns.procs[0].wait(timeout=5) is not None
    assert spawns.pipes_closed()


def test_an_optional_job_failure_still_runs_and_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bounded, "_USE_JOB", True)
    monkeypatch.setattr(JobObject, "create", classmethod(lambda cls, memory=None: None))
    result = run("print('ok')", tmp_path, memory_bytes=1 << 30, job_required=False)
    assert (result.status, result.job_failed) == ("exited", True)
    assert result.stdout.strip() == b"ok"


def _fd_is_open(fd: int) -> bool:
    try:
        os.fstat(fd)
    except OSError:
        return False
    return True


@pytest.mark.parametrize("error", [ValueError("x"), RuntimeError("x"), OSError("x")])
def test_a_failing_stdin_write_ends_silently_and_closes_its_fd(
    monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    reported: list[object] = []
    monkeypatch.setattr(threading, "excepthook", reported.append)
    read_fd, write_fd = os.pipe()

    def fail(fd: int, data: object) -> int:
        raise error

    monkeypatch.setattr(os, "write", fail)
    thread = threading.Thread(target=bounded._write_all, args=(write_fd, b"data"))
    thread.start()
    thread.join(5)
    monkeypatch.undo()
    try:
        assert not thread.is_alive()
        assert reported == []
        assert not _fd_is_open(write_fd)
        assert os.read(read_fd, 10) == b""
    finally:
        os.close(read_fd)


def _sleeper() -> subprocess.Popen[bytes]:
    return subprocess.Popen(py("import time; time.sleep(60)"), start_new_session=True)  # noqa: S603


def _spy_killpg(monkeypatch: pytest.MonkeyPatch, *, real: bool) -> list[tuple[int, int]]:
    calls: list[tuple[int, int]] = []
    real_killpg = os.killpg

    def spy(pgid: int, sig: int) -> None:
        calls.append((pgid, sig))
        if real:
            real_killpg(pgid, sig)

    monkeypatch.setattr(os, "killpg", spy)
    return calls


@posix_only
def test_the_group_is_killed_while_the_leader_is_unreaped(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _spy_killpg(monkeypatch, real=True)
    proc = _sleeper()
    try:
        bounded._kill(proc, None)
        assert proc.wait(timeout=5) == -signal.SIGKILL
        assert calls == [(proc.pid, signal.SIGKILL)]
    finally:
        proc.kill()
        proc.wait()


@posix_only
def test_the_group_of_an_exited_unreaped_leader_is_still_killed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _spy_killpg(monkeypatch, real=False)
    proc = subprocess.Popen(py("pass"), start_new_session=True)  # noqa: S603
    try:
        deadline = time.monotonic() + 20
        while not bounded._has_exited(proc):
            assert time.monotonic() < deadline
            time.sleep(0.01)
        bounded._kill(proc, None)
        assert calls == [(proc.pid, signal.SIGKILL)]
    finally:
        proc.wait()


@posix_only
@pytest.mark.skipif(not hasattr(os, "waitid"), reason="needs waitid")
def test_no_group_is_killed_once_someone_else_reaped_the_leader(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _spy_killpg(monkeypatch, real=False)

    def reaped(*args: object) -> None:
        raise ChildProcessError

    monkeypatch.setattr(os, "waitid", reaped)
    proc = _sleeper()
    try:
        bounded._kill(proc, None)
        assert proc.wait(timeout=5) == -signal.SIGKILL
        assert calls == []
    finally:
        proc.kill()
        proc.wait()


@posix_only
def test_no_group_is_killed_once_the_leader_is_reaped(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _spy_killpg(monkeypatch, real=False)
    proc = subprocess.Popen(py("pass"), start_new_session=True)  # noqa: S603
    proc.wait()
    bounded._kill(proc, None)
    assert calls == []


SLEEP = "import time; time.sleep(60)"
SETTLE = 5.0


def _open_fds() -> set[int]:
    return {int(name) for name in os.listdir("/dev/fd") if _fd_is_open(int(name))}


def _assert_no_fd_leak(before: set[int]) -> None:
    """Started readers close their duplicate once the killed child's pipes hit EOF."""
    deadline = time.monotonic() + SETTLE
    while time.monotonic() < deadline:
        leaked = _open_fds() - before
        if not leaked:
            return
        time.sleep(0.02)
    pytest.fail(f"leaked fds: {sorted(leaked)}")


class _RecordingOs:
    """Stands in for ``os`` inside ``bounded``: records dup, read and close; the n-th dup raises."""

    def __init__(self, fail_at: int | None = None, error: BaseException | None = None) -> None:
        self.dups: list[int] = []
        self.reads: list[int] = []
        self.writes: list[int] = []
        self.closes_of: dict[int, int] = {}
        self._calls = 0
        self._fail_at = fail_at
        self._error = error

    def dup(self, fd: int) -> int:
        self._calls += 1
        if self._error is not None and self._calls - 1 == self._fail_at:
            raise self._error
        new = os.dup(fd)
        self.dups.append(new)
        self.closes_of[new] = 0
        return new

    def read(self, fd: int, size: int) -> bytes:
        self.reads.append(fd)
        return os.read(fd, size)

    def write(self, fd: int, data: Any) -> int:
        self.writes.append(fd)
        return os.write(fd, data)

    def close(self, fd: int) -> None:
        if fd in self.closes_of:
            self.closes_of[fd] += 1
        os.close(fd)

    def __getattr__(self, name: str) -> Any:
        return getattr(os, name)

    def closed_once_each(self) -> bool:
        return all(count == 1 for count in self.closes_of.values())


def _wait_closed_once_each(recorder: _RecordingOs) -> None:
    deadline = time.monotonic() + SETTLE
    while not recorder.closed_once_each() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert set(recorder.closes_of.values()) <= {1}, recorder.closes_of


def _threading_with(thread_class: type[threading.Thread]) -> Any:
    return types.SimpleNamespace(Event=threading.Event, Lock=threading.Lock, Thread=thread_class)


def _flaky_threading(fail_at: int, error: BaseException) -> Any:
    calls: list[int] = []

    class Flaky(threading.Thread):
        def start(self) -> None:
            calls.append(1)
            if len(calls) - 1 == fail_at:
                raise error
            super().start()

    return _threading_with(Flaky)


class _FakeJob(JobObject):
    def __init__(self) -> None:
        super().__init__(None)
        self.terminated = 0
        self.closed = 0

    def assign(self, process_handle: int) -> bool:
        return True

    def terminate(self) -> None:
        self.terminated += 1

    def close(self) -> None:
        self.closed += 1


def _use_fake_job(monkeypatch: pytest.MonkeyPatch) -> _FakeJob:
    job = _FakeJob()
    monkeypatch.setattr(bounded, "_USE_JOB", True)
    monkeypatch.setattr(JobObject, "create", classmethod(lambda cls, memory=None: job))
    return job


def _run_with_io(tmp_path: Path) -> BoundedResult:
    return run(
        SLEEP,
        tmp_path,
        stdin_data=b"data",
        status_cap=64,
        status_env=lambda fd: {"MF_STATUS_FD": str(fd)},
    )


FAULTS = [
    (OSError("boom"), bounded.BoundedError),
    (ValueError("boom"), bounded.BoundedError),
    (RuntimeError("boom"), bounded.BoundedError),
    (KeyboardInterrupt(), KeyboardInterrupt),
    (MemoryError(), MemoryError),
]
# Three readers (stdout, stderr, status) and the stdin writer.
STEPS = range(4)


def _fault_id(fault: tuple[BaseException, type[BaseException]]) -> str:
    return type(fault[0]).__name__


@posix_only
@pytest.mark.parametrize("fault", FAULTS, ids=_fault_id)
@pytest.mark.parametrize("step", STEPS)
@pytest.mark.parametrize("what", ["dup", "thread"])
def test_a_failure_while_starting_the_io_leaks_nothing_and_kills_the_child(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fault: tuple[BaseException, type[BaseException]],
    step: int,
    what: str,
) -> None:
    error, expected = fault
    spawns = _Spawns(monkeypatch)
    job = _use_fake_job(monkeypatch)
    recorder = _RecordingOs(step if what == "dup" else None, error if what == "dup" else None)
    monkeypatch.setattr(bounded, "os", recorder)
    if what == "thread":
        monkeypatch.setattr(bounded, "threading", _flaky_threading(step, error))
    before = _open_fds()
    with pytest.raises(expected) as info:
        _run_with_io(tmp_path)
    if expected is bounded.BoundedError:
        assert info.value.args == ()
    else:
        assert info.value is error
    assert spawns.procs[0].wait(timeout=5) == -signal.SIGKILL
    assert spawns.pipes_closed()
    assert (job.terminated, job.closed) == (1, 1)
    _assert_no_fd_leak(before)
    _wait_closed_once_each(recorder)


@posix_only
def test_an_interrupt_while_waiting_kills_the_child_and_leaks_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spawns = _Spawns(monkeypatch)
    job = _use_fake_job(monkeypatch)

    def interrupt(proc: object) -> bool:
        raise KeyboardInterrupt

    monkeypatch.setattr(bounded, "_has_exited", interrupt)
    before = _open_fds()
    with pytest.raises(KeyboardInterrupt):
        _run_with_io(tmp_path)
    assert spawns.procs[0].wait(timeout=5) == -signal.SIGKILL
    assert spawns.pipes_closed()
    assert (job.terminated, job.closed) == (1, 1)
    _assert_no_fd_leak(before)


@posix_only
def test_a_failing_status_env_leaks_no_pipe(tmp_path: Path) -> None:
    def explode(fd: int) -> dict[str, str]:
        raise KeyboardInterrupt

    before = _open_fds()
    with pytest.raises(KeyboardInterrupt):
        run(SLEEP, tmp_path, status_cap=64, status_env=explode)
    _assert_no_fd_leak(before)


@posix_only
def test_every_duplicate_is_closed_exactly_once_on_a_normal_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    recorder = _RecordingOs()
    monkeypatch.setattr(bounded, "os", recorder)
    result = run(
        "print('x')",
        tmp_path,
        stdin_data=b"data",
        status_cap=64,
        status_env=lambda fd: {"MF_STATUS_FD": str(fd)},
    )
    assert result.status == "exited"
    assert len(recorder.dups) == 4
    _wait_closed_once_each(recorder)


class _InterruptedWait(threading.Event):
    def wait(self, timeout: float | None = None) -> bool:
        raise KeyboardInterrupt


def _late_nth_thread(gate: threading.Event, finished: threading.Event, nth: int) -> Any:
    """The ``nth`` thread started has its OS thread held back and ``start`` interrupted.

    ``finished`` is set once that thread has run to its end.
    """
    starts: list[int] = []

    class Thread(threading.Thread):
        late = False

        def start(self) -> None:
            starts.append(1)
            if len(starts) == nth:
                self._started = _InterruptedWait()  # type: ignore[attr-defined]
                self.late = True
            super().start()

        def _bootstrap_inner(self) -> None:
            try:
                if self.late:
                    gate.wait(SETTLE)
                super()._bootstrap_inner()  # type: ignore[misc]
            finally:
                if self.late:
                    finished.set()

    return _threading_with(Thread)


@posix_only
def test_an_interrupt_inside_thread_start_never_lets_a_late_thread_touch_a_closed_fd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spawns = _Spawns(monkeypatch)
    recorder = _RecordingOs()
    gate = threading.Event()
    finished = threading.Event()
    monkeypatch.setattr(bounded, "os", recorder)
    monkeypatch.setattr(bounded, "threading", _late_nth_thread(gate, finished, 2))
    before = _open_fds()
    try:
        with pytest.raises(KeyboardInterrupt):
            _run_with_io(tmp_path)
        assert spawns.procs[0].wait(timeout=5) == -signal.SIGKILL
        late_fd = recorder.dups[1]
        gate.set()
        assert finished.wait(SETTLE)
        assert late_fd not in recorder.reads
        _assert_no_fd_leak(before)
        _wait_closed_once_each(recorder)
    finally:
        gate.set()


@posix_only
def test_an_interrupt_right_after_the_spawn_kills_the_child_and_leaks_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spawns = _Spawns(monkeypatch)
    real = bounded._close_fds
    calls: list[tuple[int, ...]] = []

    def interrupt_after_first(*fds: int) -> None:
        real(*fds)
        calls.append(fds)
        if len(calls) == 1:
            raise KeyboardInterrupt

    monkeypatch.setattr(bounded, "_close_fds", interrupt_after_first)
    before = _open_fds()
    with pytest.raises(KeyboardInterrupt):
        _run_with_io(tmp_path)
    assert spawns.procs[0].wait(timeout=5) == -signal.SIGKILL
    assert spawns.pipes_closed()
    _assert_no_fd_leak(before)


@posix_only
def test_an_interrupt_inside_the_writer_start_never_lets_it_write_to_a_closed_fd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spawns = _Spawns(monkeypatch)
    recorder = _RecordingOs()
    gate = threading.Event()
    finished = threading.Event()
    monkeypatch.setattr(bounded, "os", recorder)
    # Three readers (stdout, stderr, status), then the stdin writer.
    monkeypatch.setattr(bounded, "threading", _late_nth_thread(gate, finished, 4))
    before = _open_fds()
    try:
        with pytest.raises(KeyboardInterrupt):
            _run_with_io(tmp_path)
        assert spawns.procs[0].wait(timeout=5) == -signal.SIGKILL
        writer_fd = recorder.dups[3]
        gate.set()
        assert finished.wait(SETTLE)
        assert writer_fd not in recorder.writes
        _assert_no_fd_leak(before)
        _wait_closed_once_each(recorder)
    finally:
        gate.set()


# --- the child is held until it is in its job object ------------------------------------------


class _Order(_FakeJob):
    events: list[str]

    def assign(self, process_handle: int) -> bool:
        self.events.append("assign")
        return super().assign(process_handle)


def _record_order(monkeypatch: pytest.MonkeyPatch, *, resumed: bool = True) -> list[str]:
    events: list[str] = []
    job = _Order()
    job.events = events
    monkeypatch.setattr(bounded, "_USE_JOB", True)
    monkeypatch.setattr(JobObject, "create", classmethod(lambda cls, memory=None: job))

    def resume(handle: int) -> bool:
        events.append("resume")
        return resumed

    monkeypatch.setattr(bounded, "resume_process", resume)
    return events


@posix_only
def test_the_child_is_resumed_only_after_it_is_in_the_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events = _record_order(monkeypatch)
    result = run("print('ok')", tmp_path, memory_bytes=1 << 30)
    assert events == ["assign", "resume"]
    assert result.stdout.strip() == b"ok"


@posix_only
def test_a_failed_resume_kills_the_child_and_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spawns = _Spawns(monkeypatch)
    events = _record_order(monkeypatch, resumed=False)
    with pytest.raises(BoundedError) as info:
        run("import time; time.sleep(60)", tmp_path, memory_bytes=1 << 30)
    assert info.value.args == ()
    assert events == ["assign", "resume"]
    assert spawns.procs[0].wait(timeout=5) == -signal.SIGKILL
    assert spawns.pipes_closed()


@posix_only
def test_a_required_job_that_cannot_hold_the_child_never_resumes_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spawns = _Spawns(monkeypatch)
    events = _record_order(monkeypatch)
    monkeypatch.setattr(JobObject, "create", classmethod(lambda cls, memory=None: None))
    with pytest.raises(BoundedError):
        run("import time; time.sleep(60)", tmp_path, memory_bytes=1 << 30)
    assert events == []
    assert spawns.procs[0].wait(timeout=5) == -signal.SIGKILL


@posix_only
def test_an_optional_job_failure_still_resumes_the_child(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events = _record_order(monkeypatch)
    monkeypatch.setattr(JobObject, "create", classmethod(lambda cls, memory=None: None))
    result = run("print('ok')", tmp_path, memory_bytes=1 << 30, job_required=False)
    assert events == ["resume"]
    assert (result.status, result.job_failed) == ("exited", True)


windows_only = pytest.mark.skipif(sys.platform != "win32", reason="job objects exist on Windows")


@windows_only
def test_a_real_job_holds_and_resumes_the_child(tmp_path: Path) -> None:
    result = run("print('ok')", tmp_path, memory_bytes=1 << 30)
    assert (result.status, result.job_failed) == ("exited", False)
    assert result.stdout.strip() == b"ok"


@windows_only
def test_a_real_failed_assign_with_a_required_job_raises_and_kills_the_child(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spawns = _Spawns(monkeypatch)
    monkeypatch.setattr(JobObject, "assign", lambda self, handle: False)
    with pytest.raises(BoundedError):
        run(SLEEP, tmp_path, memory_bytes=1 << 30)
    assert spawns.procs[0].wait(timeout=5) is not None


@pytest.mark.parametrize("use_job", [True, False])
def test_windows_creates_the_child_suspended_exactly_when_a_job_holds_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, use_job: bool
) -> None:
    flags: list[int] = []

    def popen(*args: Any, **kwargs: Any) -> None:
        flags.append(kwargs["creationflags"])
        raise OSError

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200, raising=False)
    monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.setattr(bounded, "_USE_JOB", use_job)
    with pytest.raises(BoundedError):
        bounded._spawn(["x"], {}, tmp_path, stdin_pipe=False)
    assert bool(flags[0] & 0x4) is use_job


def test_resume_is_inert_off_windows() -> None:
    from mailferret.subproc.jobobject import resume_process

    if sys.platform != "win32":
        assert resume_process(0) is True
