"""Injectable environment for `register`: tests replace every external effect."""

from __future__ import annotations

import getpass
import http.client
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol
from urllib.parse import quote

from platformdirs import user_cache_path

from mailferret import __version__
from mailferret.limits import REGISTER_HELPER_SECONDS
from mailferret.registration.files import RegistrationError

_UV_CACHE_PART = re.compile(r"(archive|environments|builds)-v\d+")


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
    """The account the process runs as, from the euid (not `$USER`)."""
    if sys.platform != "win32":
        import pwd

        try:
            return pwd.getpwuid(os.geteuid()).pw_name
        except KeyError:
            pass
    return getpass.getuser()


def _inside(path: str, root: str) -> bool:
    return Path(path).is_relative_to(root)


def search_path(s: Services) -> str:
    """PATH without empty or relative entries, the cwd itself and WSL mount entries."""
    cwd = os.path.realpath(s.cwd)
    mount = os.path.realpath(s.wsl_mount)
    keep = []
    for entry in (s.env.get("PATH") or "").split(os.pathsep):
        if not entry or not os.path.isabs(entry):
            continue
        real = os.path.realpath(entry)
        if real == cwd or (s.platform == "linux" and _inside(real, mount)):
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
    if s.platform == "linux" and _inside(os.path.realpath(found), os.path.realpath(s.wsl_mount)):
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


def run_process(argv: Sequence[str], cwd: Path | None = None) -> RunResult:
    try:
        proc = subprocess.run(  # noqa: S603
            list(argv),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=REGISTER_HELPER_SECONDS,
            cwd=cwd,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ProcessError(f"{Path(argv[0]).name} could not run: {type(exc).__name__}") from None
    return RunResult(proc.returncode, proc.stdout, proc.stderr)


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
    wsl_mount: Path = Path("/mnt")
