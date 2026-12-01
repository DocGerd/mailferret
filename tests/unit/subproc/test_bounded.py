from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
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
