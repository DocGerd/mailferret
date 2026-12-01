"""Injectable environment for `register`: tests replace every external effect."""

from __future__ import annotations

import contextlib
import getpass
import http.client
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import IO, Protocol
from urllib.parse import quote

from platformdirs import user_cache_path

from mailferret import __version__
from mailferret.limits import (
    REGISTER_HELPER_SECONDS,
    REGISTER_KILL_WAIT_SECONDS,
    REGISTER_STDERR_BYTES,
    REGISTER_STDOUT_BYTES,
    WSL_CONF_BYTES,
)
from mailferret.registration.files import RegistrationError

_UV_CACHE_PART = re.compile(r"(archive|environments|builds)-v\d+")
_WSL_CONF = Path("/etc/wsl.conf")
_DEFAULT_MOUNT = Path("/mnt")


class ProcessError(RegistrationError):
    """A helper process could not run or timed out."""


@dataclass(frozen=True)
class RunResult:
    returncode: int
    stdout: str
    stderr: str


class Which(Protocol):
    def __call__(self, cmd: str, *, path: str | None = None) -> str | None: ...


Runner = Callable[[Sequence[str], Path | None], RunResult]


def euid() -> int:
    if sys.platform == "win32":
        return -1
    return os.geteuid()


def login_name() -> str:
    """The account the process runs as, from the euid (not `$USER`); POSIX never guesses."""
    if sys.platform == "win32":
        return getpass.getuser()
    import pwd

    try:
        return pwd.getpwuid(os.geteuid()).pw_name
    except KeyError:
        raise RegistrationError("the current user has no passwd entry") from None


def _conf_roots(text: str) -> list[Path]:
    """Every absolute `root` value of an `[automount]` section; malformed lines are skipped."""
    roots: list[Path] = []
    section = ""
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("["):
            section = line[1:].split("]", 1)[0].strip().lower()
            continue
        key, sep, raw = line.partition("=")
        if not sep or section != "automount" or key.strip().lower() != "root":
            continue
        raw = raw.strip()
        candidates = []
        if raw[:1] in ('"', "'") and raw[0] in raw[1:]:
            candidates.append(raw[1:].split(raw[0], 1)[0])
        candidates.append(re.split(r"[\s#]", raw, maxsplit=1)[0].strip("\"'"))
        for value in candidates:
            if value and value.isprintable() and PurePosixPath(value).is_absolute():
                roots.append(Path(value))
    return roots


def automount_roots(conf: Path | None = None) -> tuple[Path, ...]:
    """Every `automount.root` the wsl.conf names (duplicates included), without `/mnt`."""
    try:
        with (conf or _WSL_CONF).open("r", encoding="utf-8") as fh:
            text = fh.read(WSL_CONF_BYTES)
    except (OSError, UnicodeDecodeError):
        return ()
    return tuple(dict.fromkeys(_conf_roots(text)))


def automount_root(conf: Path | None = None) -> Path:
    """The first `automount.root` of wsl.conf (WSL keeps the first), else `/mnt`."""
    return next(iter(automount_roots(conf)), _DEFAULT_MOUNT)


def excluded_mount_roots(conf: Path | None = None) -> tuple[Path, ...]:
    """The roots whose binaries are never run: every configured root and always `/mnt`."""
    return tuple(dict.fromkeys((*automount_roots(conf), _DEFAULT_MOUNT)))


def _mount_roots(s: Services) -> list[str]:
    roots = (*s.excluded_mounts, s.wsl_mount, _DEFAULT_MOUNT)
    return [os.path.realpath(r) for r in roots]


def _inside(path: str, root: str) -> bool:
    return Path(path).is_relative_to(root)


def search_path(s: Services) -> str:
    """PATH without empty or relative entries, the cwd itself and WSL mount entries."""
    cwd = os.path.realpath(s.cwd)
    mounts = _mount_roots(s)
    keep = []
    for entry in (s.env.get("PATH") or "").split(os.pathsep):
        if not entry or not os.path.isabs(entry):
            continue
        real = os.path.realpath(entry)
        if real == cwd or (s.platform == "linux" and any(_inside(real, m) for m in mounts)):
            continue
        keep.append(entry)
    return os.pathsep.join(keep)


@dataclass(frozen=True)
class Lookup:
    path: str | None
    excluded: str | None = None


def _exclusion(s: Services, found: str, *, exe_only: bool) -> str | None:
    if not os.path.isabs(found):
        return f"found at a relative path ({plain(found)})"
    if os.path.realpath(os.path.dirname(found)) == os.path.realpath(s.cwd):
        return "found in the current directory"
    if s.platform == "linux" and any(_inside(os.path.realpath(found), m) for m in _mount_roots(s)):
        return "a Windows binary under the WSL mount"
    if exe_only and s.platform == "win32" and not found.lower().endswith(".exe"):
        return f"{plain(Path(found).name)} is not an .exe"
    return None


def lookup_tool(s: Services, name: str, *, exe_only: bool = False) -> Lookup:
    """The one tool lookup of `register`: an absolute path from a trusted PATH, else why not.

    Never the cwd, a relative or empty PATH entry, a result in the cwd or a Windows binary
    under the WSL mount (also through a symlink); `exe_only` accepts `.exe` on Windows only.
    `excluded` is set when the tool exists but was refused, to tell it from a missing one.
    """
    found = s.which(name, path=search_path(s))
    if found is not None:
        reason = _exclusion(s, found, exe_only=exe_only)
        return Lookup(found) if reason is None else Lookup(None, reason)
    raw = s.which(name, path=s.env.get("PATH"))
    if raw is None:
        return Lookup(None)
    return Lookup(
        None, _exclusion(s, raw, exe_only=exe_only) or "only in a PATH entry that is not trusted"
    )


def find_tool(s: Services, name: str, *, exe_only: bool = False) -> str | None:
    return lookup_tool(s, name, exe_only=exe_only).path


def plain(text: str) -> str:
    return "".join(c if c.isprintable() else "?" for c in text)


def _read_capped(fh: IO[bytes], cap: int) -> bytes:
    fh.seek(0)
    return fh.read(cap + 1)


def run_process(argv: Sequence[str], cwd: Path | None = None) -> RunResult:
    """Run a helper with a deadline and output caps; output goes to files, never pipes."""
    name = Path(argv[0]).name
    try:
        with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
            proc = subprocess.Popen(  # noqa: S603
                list(argv),
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=err,
                cwd=cwd or Path.cwd(),
            )
            try:
                returncode = proc.wait(timeout=REGISTER_HELPER_SECONDS)
            except subprocess.TimeoutExpired:
                proc.kill()
                with contextlib.suppress(subprocess.TimeoutExpired):
                    proc.wait(timeout=REGISTER_KILL_WAIT_SECONDS)
                raise ProcessError(f"{name} could not run: TimeoutExpired") from None
            stdout = _read_capped(out, REGISTER_STDOUT_BYTES)
            stderr = _read_capped(err, REGISTER_STDERR_BYTES)
    except OSError as exc:
        raise ProcessError(f"{name} could not run: {type(exc).__name__}") from None
    if len(stdout) > REGISTER_STDOUT_BYTES:
        raise ProcessError(f"{name} could not run: output limit exceeded")
    return RunResult(
        returncode,
        stdout.decode("utf-8", errors="replace"),
        stderr[:REGISTER_STDERR_BYTES].decode("utf-8", errors="replace"),
    )


def pypi_has_release(version: str) -> bool:
    conn = http.client.HTTPSConnection("pypi.org", timeout=REGISTER_HELPER_SECONDS)
    try:
        conn.request("GET", f"/pypi/mailferret/{quote(version, safe='')}/json")
        return conn.getresponse().status == 200
    except (OSError, http.client.HTTPException):
        return False
    finally:
        conn.close()


def persistent_mailferret(
    *,
    prefix: str | None = None,
    base_prefix: str | None = None,
    env: Mapping[str, str] | None = None,
    platform: str | None = None,
    cache_dirs: Sequence[Path] | None = None,
) -> Path | None:
    """The `mailferret` script of a venv-based install that is not the uv cache.

    pipx, `uv tool` and project venvs qualify (A§9.5 rung 2); anything else, or
    anything unrecognised, returns None.
    """
    prefix = sys.prefix if prefix is None else prefix
    base_prefix = sys.base_prefix if base_prefix is None else base_prefix
    env = os.environ if env is None else env
    platform = sys.platform if platform is None else platform
    if os.path.abspath(prefix) == os.path.abspath(base_prefix):
        return None
    root = Path(os.path.abspath(prefix))
    caches = list(cache_dirs) if cache_dirs is not None else [user_cache_path("uv")]
    if env.get("UV_CACHE_DIR"):
        caches.append(Path(env["UV_CACHE_DIR"]))
    for candidate in (root, root.resolve()):
        if any(_UV_CACHE_PART.fullmatch(part) for part in candidate.parts):
            return None
        if any(candidate.is_relative_to(Path(os.path.abspath(c))) for c in caches):
            return None
    script = root / ("Scripts/mailferret.exe" if platform == "win32" else "bin/mailferret")
    return script if script.is_file() else None


@dataclass(frozen=True)
class Services:
    data_dir: Path
    home: Path = field(default_factory=Path.home)
    cwd: Path = field(default_factory=Path.cwd)
    env: Mapping[str, str] = field(default_factory=lambda: dict(os.environ))
    platform: str = sys.platform
    version: str = __version__
    which: Which = shutil.which
    run: Runner = run_process
    is_release: Callable[[str], bool] = pypi_has_release
    persistent: Callable[[], Path | None] = persistent_mailferret
    user: Callable[[], str] = login_name
    wsl_mount: Path = field(default_factory=automount_root)
    excluded_mounts: tuple[Path, ...] = field(default_factory=excluded_mount_roots)
