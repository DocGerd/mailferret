"""Bounded subprocess: daemon readers, bounded joins, fail-closed return (A§2.1, T-06, T-17).

The return time never depends on the readers ending: a descendant that leaves the process
group (``setsid``) may keep the pipes, so at the bound the parent closes its pipe ends.
Policy (environment, classification, limits) stays with the callers.
"""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from mailferret.subproc.jobobject import JobObject, resume_process

_USE_JOB = sys.platform == "win32"
_CREATE_SUSPENDED = 0x00000004

Status = Literal["exited", "timeout", "limit_exceeded"]

_CHUNK = 64 * 1024
_JOIN_GRACE = 0.2
_POLL = 0.01


class BoundedError(Exception):
    """Spawn or setup failed; callers translate. Carries nothing from argv, env or output."""


@dataclass(frozen=True)
class BoundedResult:
    status: Status
    returncode: int | None
    # Hidden from repr: stdout may be a secret and stderr may contain one.
    stdout: bytes = field(default=b"", repr=False)
    stderr: bytes = field(default=b"", repr=False)
    # Extra channel (``status_cap``): lines that may name key owners, never leaves the classifier.
    aux: bytes = field(default=b"", repr=False)
    # No job object could be set up and none was required: no memory limit holds.
    job_failed: bool = False


class _Owned:
    """A duplicate of a fd; whoever claims it first, ``discard`` or the thread, alone closes it."""

    def __init__(self, fd: int) -> None:
        self._claim_lock = threading.Lock()
        self._claimed = False
        self._fd = os.dup(fd)

    def _claim(self) -> bool:
        with self._claim_lock:
            claimed, self._claimed = self._claimed, True
        return not claimed

    def _close(self) -> None:
        with contextlib.suppress(OSError):
            os.close(self._fd)

    def discard(self) -> None:
        """Close the duplicate unless the thread has claimed it; the thread then never uses it."""
        if self._claim():
            self._close()


class _Reader(_Owned):
    def __init__(self, fd: int, cap: int, *, truncate: bool, need_eof: bool) -> None:
        self._cap = cap
        self._truncate = truncate
        self.need_eof = need_eof
        self.data = bytearray()
        self.eof = threading.Event()
        self.breach = threading.Event()
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)
        super().__init__(fd)

    def _run(self) -> None:
        if not self._claim():
            return
        try:
            self._loop()
        finally:
            self._close()

    def _loop(self) -> None:
        while not self.stop.is_set():
            try:
                chunk = os.read(self._fd, _CHUNK)
            except OSError:
                return
            if self.stop.is_set():
                return
            if not chunk:
                self.eof.set()
                return
            room = max(self._cap - len(self.data), 0)
            self.data += chunk[:room]
            if not self._truncate and len(chunk) > room:
                self.breach.set()
                return


def _write_all(fd: int, data: bytes) -> None:
    """Write on an owned duplicate and close it, which is what ends the child's stdin."""
    view = memoryview(data)
    try:
        with contextlib.suppress(Exception):
            while view:
                view = view[os.write(fd, view) :]
    finally:
        with contextlib.suppress(Exception):
            os.close(fd)


class _Writer(_Owned):
    def __init__(self, fd: int, data: bytes) -> None:
        self._data = data
        self.thread = threading.Thread(target=self._run, daemon=True)
        super().__init__(fd)

    def _run(self) -> None:
        if self._claim():
            _write_all(self._fd, self._data)


def _group_is_ours(proc: subprocess.Popen[bytes]) -> bool:
    """Whether the leader is unreaped, so its process group id cannot have been recycled."""
    if proc.returncode is not None:
        return False
    waitid: Any = getattr(os, "waitid", None)
    if waitid is None:
        return True
    flags = os.WEXITED | os.WNOHANG | os.WNOWAIT  # type: ignore[attr-defined,unused-ignore]
    try:
        waitid(os.P_PID, proc.pid, flags)  # type: ignore[attr-defined,unused-ignore]
    except ChildProcessError:
        return False
    return True


def _kill(proc: subprocess.Popen[bytes], job: JobObject | None) -> None:
    if job is not None:
        job.terminate()
    elif sys.platform != "win32" and _group_is_ours(proc):
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGKILL)
    with contextlib.suppress(OSError):
        proc.kill()


def _has_exited(proc: subprocess.Popen[bytes]) -> bool:
    """Detect exit without reaping where possible, so ``killpg`` never meets a recycled group."""
    waitid: Any = getattr(os, "waitid", None)
    if waitid is None:
        return proc.poll() is not None
    flags = os.WEXITED | os.WNOHANG | os.WNOWAIT  # type: ignore[attr-defined,unused-ignore]
    try:
        return waitid(os.P_PID, proc.pid, flags) is not None  # type: ignore[attr-defined,unused-ignore]
    except ChildProcessError:
        return True


def _spawn(
    argv: Sequence[str],
    env: Mapping[str, str],
    cwd: Path,
    *,
    stdin_pipe: bool,
    pass_fds: tuple[int, ...] = (),
) -> subprocess.Popen[bytes]:
    stdin = subprocess.PIPE if stdin_pipe else subprocess.DEVNULL
    try:
        if sys.platform == "win32":
            flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
            if _USE_JOB:  # held until it is in its job object
                flags |= _CREATE_SUSPENDED
            return subprocess.Popen(  # noqa: S603
                list(argv),
                shell=False,
                stdin=stdin,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                close_fds=True,
                env=dict(env),
                cwd=cwd,
                bufsize=0,
                creationflags=flags,
            )
        return subprocess.Popen(  # noqa: S603
            list(argv),
            shell=False,
            stdin=stdin,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            close_fds=True,
            env=dict(env),
            cwd=cwd,
            bufsize=0,
            start_new_session=True,
            pass_fds=pass_fds,
        )
    except (OSError, ValueError):
        raise BoundedError from None


def _close_fds(*fds: int) -> None:
    for fd in fds:
        with contextlib.suppress(OSError):
            os.close(fd)


def _can_kill_reaped_group() -> bool:
    """After a normal exit, kill leftover session members only while the leader is unreaped."""
    return _USE_JOB or hasattr(os, "waitid")


def _close_pipes(proc: subprocess.Popen[bytes]) -> None:
    for pipe in (proc.stdout, proc.stderr, proc.stdin):
        if pipe is not None:
            with contextlib.suppress(OSError):
                pipe.close()


def _start_io(
    proc: subprocess.Popen[bytes],
    caps: Sequence[tuple[int, int, bool, bool]],
    stdin_data: bytes | None,
) -> list[_Reader]:
    """Start one reader per ``(fd, cap, truncate, need_eof)`` and the stdin writer; leak no fd."""
    readers: list[_Reader] = []
    writer: _Writer | None = None
    try:
        for fd, cap, truncate, need_eof in caps:
            readers.append(_Reader(fd, cap, truncate=truncate, need_eof=need_eof))
        if stdin_data is not None and proc.stdin is not None:
            writer = _Writer(proc.stdin.fileno(), stdin_data)
            proc.stdin.close()
        for reader in readers:
            reader.thread.start()
        if writer is not None:
            writer.thread.start()
    except BaseException:
        for reader in readers:
            reader.stop.set()
            reader.discard()
        if writer is not None:
            writer.discard()
        raise
    return readers


def _abort(
    proc: subprocess.Popen[bytes],
    job: JobObject | None,
    readers: Sequence[_Reader],
    status_read: int | None,
) -> None:
    """Undo a run that raised: kill the tree, then close every end this side still holds."""
    try:
        _kill(proc, job)
    finally:
        for reader in readers:
            reader.stop.set()
            reader.discard()
        _close_pipes(proc)
        if status_read is not None:
            _close_fds(status_read)
        if job is not None:
            job.close()
        with contextlib.suppress(Exception):
            proc.wait(timeout=_JOIN_GRACE)


def _attach_job(
    proc: subprocess.Popen[bytes], memory_bytes: int | None, *, required: bool
) -> tuple[JobObject | None, bool]:
    """The job object holding ``proc``, and whether it could not be set up (when not required)."""
    job = JobObject.create(memory_bytes)
    try:
        if job is not None and job.assign(int(getattr(proc, "_handle", 0))):
            return job, False
    except BaseException:
        if job is not None:
            job.close()
        raise
    if job is not None:
        job.close()
    if required:
        raise BoundedError from None
    return None, True


def _resume(proc: subprocess.Popen[bytes]) -> None:
    """Let the suspended child run; it can do nothing until then, so a failure raises."""
    if not resume_process(int(getattr(proc, "_handle", 0))):
        raise BoundedError from None


def run_bounded(
    argv: Sequence[str],
    *,
    env: Mapping[str, str],
    cwd: Path,
    deadline: float,
    stdout_cap: int,
    stderr_cap: int,
    stdin_data: bytes | None = None,
    status_cap: int | None = None,
    status_env: Callable[[int], Mapping[str, str]] | None = None,
    stderr_must_end: bool = True,
    memory_bytes: int | None = None,
    job_required: bool = True,
) -> BoundedResult:
    """Run ``argv`` and return within ``deadline`` plus a bounded grace, whatever the tree does.

    ``exited`` carries the exit status and buffers. ``timeout`` (killed at the deadline, or a
    reader not at EOF at the return) and ``limit_exceeded`` (stdout over ``stdout_cap``) discard
    every buffer. With ``status_cap`` (POSIX only) the child also gets a pipe on the same
    terms as stderr: the first ``status_cap`` bytes are kept, in ``aux``. ``status_env`` maps the
    child's fd number of that pipe to the environment entries that name it. A stderr not at EOF
    is a ``timeout`` unless ``stderr_must_end`` is false. ``stdin_data`` (even empty) gives the
    child a stdin pipe; ``None`` gives it ``/dev/null``. On Windows the child is created
    suspended, put in a job object (``memory_bytes`` is its per-process limit) and only then
    resumed; without a job, ``job_required`` raises :class:`BoundedError` and otherwise
    ``job_failed`` is set. A failed resume raises. Every parent pipe end is closed at the return.
    """
    end = time.monotonic() + deadline
    status_pipe: tuple[int, int] | None = None
    if status_cap is not None:
        if sys.platform == "win32" or status_env is None:
            raise BoundedError from None
        try:
            status_pipe = os.pipe()
        except OSError:
            raise BoundedError from None
    status_read = status_pipe[0] if status_pipe is not None else None
    proc: subprocess.Popen[bytes] | None = None
    job: JobObject | None = None
    job_failed = False
    readers: list[_Reader] = []
    try:
        try:
            child_env = dict(env)
            pass_fds: tuple[int, ...] = ()
            if status_pipe is not None and status_env is not None:
                child_env.update(status_env(status_pipe[1]))
                pass_fds = (status_pipe[1],)
            proc = _spawn(
                argv, child_env, cwd, stdin_pipe=stdin_data is not None, pass_fds=pass_fds
            )
        finally:
            if status_pipe is not None:
                _close_fds(status_pipe[1])
        if _USE_JOB:
            job, job_failed = _attach_job(proc, memory_bytes, required=job_required)
            _resume(proc)
        if proc.stdout is None or proc.stderr is None:
            raise BoundedError from None
        caps = [
            (proc.stdout.fileno(), stdout_cap, False, True),
            (proc.stderr.fileno(), stderr_cap, True, stderr_must_end),
        ]
        if status_read is not None and status_cap is not None:
            caps.append((status_read, status_cap, True, True))
        try:
            readers = _start_io(proc, caps, stdin_data)
        except (OSError, ValueError, RuntimeError):
            raise BoundedError from None
        if status_read is not None:
            fd, status_read = status_read, None
            _close_fds(fd)
        out = readers[0]

        status: Status = "exited"
        while True:
            if out.breach.is_set():
                status = "limit_exceeded"
                break
            if _has_exited(proc):
                break
            if time.monotonic() >= end:
                status = "timeout"
                break
            time.sleep(_POLL)

        if status == "exited":
            for reader in readers:
                if reader.need_eof:
                    reader.thread.join(max(0.0, end - time.monotonic()))
            if out.breach.is_set():
                status = "limit_exceeded"
            elif not all(r.eof.is_set() for r in readers if r.need_eof):
                status = "timeout"

        # The leader is still unreaped here where ``waitid`` exists, so its group id is still ours.
        if status != "exited" or _can_kill_reaped_group():
            _kill(proc, job)
        for reader in readers:
            reader.stop.set()
        for reader in readers:
            if status != "exited" or not reader.need_eof:
                reader.thread.join(_JOIN_GRACE)
        try:
            returncode: int | None = proc.wait(timeout=_JOIN_GRACE)
        except subprocess.TimeoutExpired:
            returncode = None
        _close_pipes(proc)
        if job is not None:
            job.close()
    except BaseException:
        if proc is not None:
            _abort(proc, job, readers, status_read)
        elif status_read is not None:
            _close_fds(status_read)
        raise
    if status != "exited":
        return BoundedResult(status, returncode, job_failed=job_failed)
    aux = bytes(readers[2].data) if len(readers) > 2 else b""
    return BoundedResult(
        status, returncode, bytes(out.data), bytes(readers[1].data), aux, job_failed
    )
