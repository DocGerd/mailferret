"""Bounded credential subprocess: the shared runner under the credential policy (A§2.1, T-17).

Fail closed: every runner failure is a :class:`CredentialBackendError`. A job object is required.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from mailferret.credentials.errors import Cause, CredentialBackendError
from mailferret.subproc import BoundedError, BoundedResult, JobObject
from mailferret.subproc import run_bounded as _run_bounded

__all__ = ["BoundedResult", "job_memory_cap_unavailable", "minimal_env", "run_bounded"]

_POSIX_ENV = ("PATH", "HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "LC_CTYPE", "TZ")
_WINDOWS_ENV = ("SYSTEMROOT", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PATH", "TEMP", "TMP")


def minimal_env(
    environ: Mapping[str, str],
    extra: Mapping[str, str] | None = None,
    *,
    names: Sequence[str] = (),
) -> dict[str, str]:
    base = _WINDOWS_ENV if sys.platform == "win32" else _POSIX_ENV
    env = {k: environ[k] for k in (*base, *names) if k in environ}
    if extra:
        env.update(extra)
    return env


def job_memory_cap_unavailable(memory_bytes: int) -> bool:
    """On Windows, whether no job object with this memory limit could be made; never elsewhere."""
    if sys.platform != "win32":
        return False
    try:
        job = JobObject.create(memory_bytes)
    except OSError:
        return True
    if job is None:
        return True
    job.close()
    return False


def _start_cause(argv: Sequence[str]) -> Cause:
    """Why the command did not start, from the file system state of ``argv[0]`` alone."""
    try:
        exe = Path(argv[0])
        if not exe.is_absolute():
            return Cause.COMMAND_NOT_ABSOLUTE
        if not exe.exists():
            return Cause.COMMAND_NOT_FOUND
        if exe.is_dir() or not os.access(exe, os.X_OK):
            return Cause.COMMAND_NOT_EXECUTABLE
    except (IndexError, OSError, ValueError):
        pass
    return Cause.COMMAND_NOT_STARTED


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
) -> BoundedResult:
    """:func:`mailferret.subproc.run_bounded` with the credential policy."""
    try:
        return _run_bounded(
            argv,
            env=env,
            cwd=cwd,
            deadline=deadline,
            stdout_cap=stdout_cap,
            stderr_cap=stderr_cap,
            stdin_data=stdin_data,
            status_cap=status_cap,
            status_env=status_env,
        )
    except BoundedError:
        pass
    # Raised outside the handler: the cause chain must not keep the OSError (it names argv[0]).
    raise CredentialBackendError(_start_cause(argv)) from None


def _fixed_root() -> Path:
    """A system location independent of the process cwd and current drive."""
    if sys.platform == "win32":
        root = os.environ.get("SYSTEMROOT", "")
        if Path(root).is_absolute() and os.path.isdir(root):
            return Path(root)
        raise CredentialBackendError(Cause.COMMAND_NOT_STARTED) from None
    return Path("/")


def process_cwd(data_dir: Path, *, create: bool) -> Path:
    """The cwd of a credential process. With ``create`` off nothing is made: an existing
    ``data_dir`` is used, else a fixed system directory no user or mail input can influence."""
    if not create:
        return data_dir if os.path.isdir(data_dir) else _fixed_root()
    try:
        data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    except OSError:
        made = False
    else:
        made = True
    if not made:  # raised outside the handler: no OSError (it names the path) in the context
        raise CredentialBackendError(Cause.DATA_DIR) from None
    return data_dir
