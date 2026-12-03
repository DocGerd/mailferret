"""`register claude-desktop`, including the WSL launcher script (A§9.6, T-12)."""

from __future__ import annotations

import json
import os
import re
import shlex
import stat
from collections.abc import Callable
from pathlib import Path, PureWindowsPath
from typing import Any

from mailferret.registration.discovery import desktop_candidates, regular_config_path
from mailferret.registration.files import (
    DuplicateEntryError,
    RegistrationError,
    atomic_write_text,
    backup_file,
    merge_server,
    preflight_server,
    prune_backups,
)
from mailferret.registration.launch import (
    Launch,
    install_constraints,
    prepare_data_dir,
    refuse_dangling_symlink,
    select_launch,
)
from mailferret.registration.runtime import Services, euid, find_tool

NAME = "mailferret"
LAUNCHER_NAME = "launch-claude-desktop.sh"
_SCRIPT_MODE = 0o700


_SAFE_ARG = re.compile(r"[A-Za-z0-9._/+@-]+")


class UnsafeArgumentError(RegistrationError):
    """A `wsl.exe` argument is outside the allowlist; its quoting is undocumented."""


def _is_wsl(s: Services) -> bool:
    return s.platform == "linux" and bool(s.env.get("WSL_DISTRO_NAME"))


def _config_target(s: Services, desktop_config: Path | None) -> Path:
    if desktop_config is not None:
        return Path(os.path.abspath(desktop_config))
    found = desktop_candidates(s.platform, s.env, s.home, wsl_mount=s.wsl_mount)
    hint = "pass --desktop-config <path>"
    if any(c.kind == "msix" for c in found):
        raise RegistrationError(
            f"an MSIX install was found; its config path is not assumed: {hint}"
        )
    if len(found) == 1:
        return found[0].path
    if _is_wsl(s):
        raise RegistrationError(
            f"found {len(found)} Claude Desktop configs under the mount: {hint}"
        )
    documented = regular_config_path(s.platform, s.env, s.home)
    if documented is None:
        raise RegistrationError(f"no Claude Desktop config path for this platform: {hint}")
    return documented


def _windows_wsl_exe(s: Services) -> str:
    wslpath = find_tool(s, "wslpath")
    if wslpath is None:
        raise RegistrationError("wslpath not found; cannot convert the wsl.exe path")
    try:
        drives = sorted(s.wsl_mount.glob("[a-zA-Z]"))
    except OSError:
        drives = []
    for drive in drives:
        exe = drive / "Windows" / "System32" / "wsl.exe"
        if exe.is_file():
            out = s.run([wslpath, "-w", str(exe)], None).stdout.strip()
            if PureWindowsPath(out).is_absolute():
                return out
            raise RegistrationError("wslpath did not return an absolute Windows path")
    raise RegistrationError(f"wsl.exe not found under {s.wsl_mount}/<drive>/Windows/System32")


def launcher_text(launch: Launch) -> str:
    return "#!/bin/sh\nexec " + shlex.join(launch.argv) + "\n"


def unsafe_arguments(script: Path, distro: str, user: str) -> list[str]:
    """The `wsl.exe` argument values outside `[A-Za-z0-9._/+@-]`, named by role."""
    values = (("launcher path", str(script)), ("distribution name", distro), ("user name", user))
    return [role for role, value in values if not _SAFE_ARG.fullmatch(value)]


def _check_script(path: Path, text: str) -> None:
    try:
        info = path.lstat()
        matches = (
            not stat.S_ISLNK(info.st_mode)
            and info.st_uid == euid()
            and stat.S_IMODE(info.st_mode) == _SCRIPT_MODE
            and path.read_text("utf-8") == text
        )
    except (OSError, UnicodeDecodeError):
        matches = False
    if not matches:
        raise RegistrationError(f"{path.name} does not match what was written")


def write_launcher(path: Path, text: str) -> Path | None:
    """Write the launcher script; returns a backup of a differing existing one."""
    prepare_data_dir(path.parent)
    if path.is_symlink():
        raise RegistrationError(f"{path.name} is a symlink; not writing it")
    backup: Path | None = None
    try:
        present = path.exists()
        if present and not path.is_file():
            raise RegistrationError(f"{path.name} is not a regular file; not writing it")
        before = path.stat() if present else None
        current = path.read_text("utf-8") if present else None
    except (OSError, UnicodeDecodeError) as exc:
        raise RegistrationError(f"cannot read {path.name}: {type(exc).__name__}") from None
    if before is not None:
        if before.st_uid != euid():
            raise RegistrationError(f"{path.name} is owned by another user; not replacing it")
        same = current == text
        if same and stat.S_IMODE(before.st_mode) == _SCRIPT_MODE:
            return None
        backup = None if same else backup_file(path)
        atomic_write_text(path, text, mode=_SCRIPT_MODE, expect=before)
    else:
        atomic_write_text(path, text, mode=_SCRIPT_MODE, exclusive=True)
    _check_script(path, text)
    if backup is not None:
        prune_backups(path, keep=backup)
    return backup


def register_claude_desktop(
    s: Services,
    *,
    desktop_config: Path | None = None,
    print_only: bool = False,
    force: bool = False,
    announce: Callable[[str], None] | None = None,
) -> list[str]:
    target = _config_target(s, desktop_config)
    launch = select_launch(s, print_only=print_only)
    script: Path | None = None
    unsafe: list[str] = []
    text = ""
    entry: dict[str, Any] = {"command": launch.command, "args": list(launch.args)}
    if _is_wsl(s):
        script = Path(os.path.realpath(s.data_dir)) / LAUNCHER_NAME
        distro = s.env["WSL_DISTRO_NAME"]
        user = s.user()
        unsafe = unsafe_arguments(script, distro, user)
        if unsafe and not print_only:
            hint = (
                "; point XDG_DATA_HOME at a directory whose path uses only those characters"
                if "launcher path" in unsafe
                else ""
            )
            raise UnsafeArgumentError(
                f"the {' and the '.join(unsafe)} passed to wsl.exe has characters outside "
                f"[A-Za-z0-9._/+@-] and its argument quoting is undocumented{hint}; "
                "use --print"
            )
        text = launcher_text(launch)
        entry = {
            "command": _windows_wsl_exe(s),
            "args": ["-d", distro, "-u", user, "--exec", str(script)],
        }

    if print_only:
        out = [f"Add to {target}:", json.dumps({"mcpServers": {NAME: entry}}, indent=2)]
        if script is not None:
            out += [f"Launcher script {script}:", text.rstrip("\n")]
            if unsafe:
                out.append(
                    f"A real run refuses this entry: the {' and the '.join(unsafe)} has "
                    "characters outside [A-Za-z0-9._/+@-] (see XDG_DATA_HOME)."
                )
        if not launch.absolute:
            out.append(
                "Nothing is registered and this launcher is not an absolute path: a real run "
                "needs uvx or a persistent mailferret install."
            )
        if launch.constraints is not None:
            out.append(f"Constraints file (copied by a real run): {launch.constraints}")
        return out

    try:
        preflight_server(target, NAME, entry, replace=force)
    except DuplicateEntryError as exc:
        raise RegistrationError(f"{exc}; --force replaces it") from None
    command_line = f"Server command: {shlex.join(launch.argv)}"
    out = []
    if announce is not None:
        announce(command_line)
    else:
        out.append(command_line)
    if launch.constraints is not None or script is not None:
        refuse_dangling_symlink(s.data_dir)
    if launch.constraints is not None:
        prepare_data_dir(launch.constraints.parent)
        install_constraints(launch.constraints)
    if script is not None:
        backup = write_launcher(script, text)
        out.append(f"Launcher script: {script}" + (f" (backup {backup})" if backup else ""))
    try:
        backup = merge_server(target, NAME, entry, replace=force)
    except DuplicateEntryError as exc:
        raise RegistrationError(f"{exc}; --force replaces it") from None
    out.append(f"Registered {NAME!r} in {target}" + (f" (backup {backup})" if backup else ""))
    out.append("Next: restart Claude Desktop, then run `mailferret doctor`.")
    return out
