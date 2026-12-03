"""Launcher selection (A§9.5) and the constraints file copy (A§9.4)."""

from __future__ import annotations

import os
import stat
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

from mailferret.registration.files import (
    RegistrationError,
    atomic_write_text,
    backup_file,
    prune_backups,
)
from mailferret.registration.runtime import Services, euid, lookup_tool, plain

PYTHON_RANGE = ">=3.13,<3.16"
_PRIVATE_DIR = 0o700
_PRIVATE_FILE = 0o600


class LaunchError(RegistrationError):
    """No launcher can be chosen; only `--print` is allowed."""


@dataclass(frozen=True)
class Launch:
    command: str
    args: tuple[str, ...]
    constraints: Path | None = None
    absolute: bool = True

    @property
    def argv(self) -> list[str]:
        return [self.command, *self.args]


def constraints_target(s: Services) -> Path:
    return Path(os.path.realpath(s.data_dir)) / f"constraints-{s.version}.txt"


def uvx_args(constraints: Path, version: str) -> tuple[str, ...]:
    return (
        "--no-build",
        "--python",
        PYTHON_RANGE,
        "--constraints",
        str(constraints),
        "--from",
        f"mailferret=={version}",
        "mailferret",
        "serve",
    )


def select_launch(s: Services, *, print_only: bool) -> Launch:
    """Pick the launcher without writing anything (A§9.5 rungs 1-3)."""
    target = constraints_target(s)
    uvx = lookup_tool(s, "uvx", exe_only=True)
    found = uvx.path
    if found and s.is_release(s.version):
        return Launch(found, uvx_args(target, s.version), target)
    persistent = s.persistent()
    if persistent is not None:
        return Launch(str(persistent), ("serve",))
    if print_only:
        return Launch("uvx", uvx_args(target, s.version), target, absolute=False)
    refused = f" (uvx found but not used: {uvx.excluded})" if uvx.excluded else ""
    raise LaunchError(
        "no usable launcher: need uvx with this version on PyPI, or a pipx, `uv tool` or venv "
        f"install of mailferret{refused}; use --print for a snippet"
    )


def refuse_dangling_symlink(path: Path) -> None:
    """Refuse a path with a dangling symlink or junction in it; call before any `realpath`."""
    for part in (path, *path.parents):
        if (part.is_symlink() or part.is_junction()) and not part.exists():
            raise RegistrationError(
                f"{plain(part.name)} is a dangling symlink or junction; not writing there"
            )


def prepare_data_dir(path: Path) -> Path:
    """Create the data dir 0700; refuse an existing one others can write to."""
    refuse_dangling_symlink(path)
    path = Path(os.path.realpath(path))
    if os.name == "posix" and path.exists():
        info = path.stat()
        if info.st_uid != euid() or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
            raise RegistrationError(
                f"{plain(path.name)} is not private to this user; not writing there"
            )
    else:
        os.makedirs(path, mode=_PRIVATE_DIR, exist_ok=True)
        if os.name == "posix":
            path.chmod(_PRIVATE_DIR)
    return path


def packaged_constraints() -> str:
    return resources.files("mailferret.registration").joinpath("constraints.txt").read_text("utf-8")


def install_constraints(target: Path) -> Path | None:
    """Copy the packaged constraints to `target`; returns a backup of a differing file."""
    text = packaged_constraints()
    if target.is_symlink():
        raise RegistrationError(f"{plain(target.name)} is a symlink; not writing it")
    try:
        present = target.exists()
        if present and not target.is_file():
            raise RegistrationError(f"{target.name} is not a regular file; not writing it")
        current = target.read_text("utf-8") if present else None
        before = target.stat() if present else None
    except (OSError, UnicodeDecodeError) as exc:
        raise RegistrationError(f"cannot read {target.name}: {type(exc).__name__}") from None
    if before is None:
        atomic_write_text(target, text, mode=_PRIVATE_FILE, exclusive=True)
        return None
    if os.name == "posix" and (
        before.st_uid != euid() or before.st_mode & (stat.S_IWGRP | stat.S_IWOTH)
    ):
        raise RegistrationError(f"{target.name} is not private to this user; not trusting it")
    if current == text:
        return None
    backup = backup_file(target)
    atomic_write_text(target, text, mode=_PRIVATE_FILE, expect=before)
    prune_backups(target, keep=backup)
    return backup
