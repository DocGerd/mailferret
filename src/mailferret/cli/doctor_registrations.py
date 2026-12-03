"""Registration checks of ``doctor`` (A§9.5, A§9.6, T-11, T-12).

Read-only: nothing here writes, runs a launcher or reaches the network. The client's own PATH
is not visible from here (A§9.2), so a bare launcher name is reported, not resolved.
"""

from __future__ import annotations

import json
import os
import shlex
import stat
import sys
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Final

from mailferret.cli.doctor_report import (
    Report,
    permission_problems,
    posix,
    printable,
    shown,
    writable_by_others,
)
from mailferret.limits import DOCTOR_FILE_MAX_BYTES, DOCTOR_SCRIPT_MAX_BYTES
from mailferret.registration.discovery import claude_code_scope_file, desktop_candidates
from mailferret.registration.plugin import PluginInstall, detect_plugins
from mailferret.registration.runtime import Services, lookup_tool

NAME: Final = "mailferret"
_CLAUDE_CODE_SCOPES: Final = ("user", "local", "project")


@dataclass(frozen=True)
class Found:
    label: str
    scope: str | None
    entry: dict[str, Any]
    where: str = ""


def uid_of(user: str) -> int | None:
    """The uid of the ``-u`` user of a ``wsl.exe`` entry (a seam: tests cannot chown)."""
    if sys.platform == "win32":
        return None
    import pwd

    try:
        return pwd.getpwnam(user).pw_uid
    except KeyError:
        return None


class NotARegularFileError(OSError):
    pass


def _read_regular(path: Path, limit: int) -> bytes:
    """At most ``limit`` bytes of a regular file; a FIFO or device is refused unread."""
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise NotARegularFileError
        return os.read(fd, limit)
    finally:
        os.close(fd)


def _read_json(path: Path) -> tuple[dict[str, Any] | None, str | None]:
    try:
        raw = _read_regular(path, DOCTOR_FILE_MAX_BYTES + 1)
    except FileNotFoundError:
        return None, None
    except NotARegularFileError:
        return None, "is not a regular file"
    except OSError:
        return None, "cannot be read"
    if len(raw) > DOCTOR_FILE_MAX_BYTES:
        return None, "is too large to read"
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        return None, "is not valid JSON"
    if not isinstance(data, dict):
        return None, "is not a JSON object"
    return data, None


def _entry_of(holder: object) -> dict[str, Any] | None:
    servers = holder.get("mcpServers") if isinstance(holder, dict) else None
    entry = servers.get(NAME) if isinstance(servers, dict) else None
    return entry if isinstance(entry, dict) else None


def _claude_code(s: Services, report: Report) -> list[Found]:
    found: list[Found] = []
    user_file = claude_code_scope_file("user", s.home, s.cwd)
    data, problem = _read_json(user_file)
    if problem:
        report.warn(f"{shown(user_file)} {problem}; its registrations were not checked")
    if data is not None:
        top = _entry_of(data)
        if top is not None:
            found.append(Found(f"Claude Code user scope ({shown(user_file)})", "user", top))
        projects = data.get("projects")
        for project, holder in (projects if isinstance(projects, dict) else {}).items():
            entry = _entry_of(holder)
            if entry is not None:
                label = f"Claude Code local scope, project {shown(project)}"
                found.append(Found(label, "local", entry, where=str(project)))
    project_file = claude_code_scope_file("project", s.home, s.cwd)
    data, problem = _read_json(project_file)
    if problem:
        report.warn(f"{shown(project_file)} {problem}; its registrations were not checked")
    entry = _entry_of(data)
    if entry is not None:
        found.append(Found(f"Claude Code project scope ({shown(project_file)})", "project", entry))
    return found


def _desktop(s: Services, report: Report, extra: tuple[Path, ...]) -> list[Found]:
    paths: dict[str, Path] = {}
    for candidate in desktop_candidates(s.platform, s.env, s.home, wsl_mount=s.wsl_mount):
        if candidate.kind == "msix":
            report.info(
                "Claude Desktop MSIX install: its config path is not assumed, so a mailferret "
                "entry there was not checked; pass --desktop-config <path> to check it (not "
                "needed if you installed the plugin); the install is at "
                f"{printable(candidate.path)}"
            )
        else:
            paths[os.path.realpath(candidate.path)] = candidate.path
    for path in extra:
        paths[os.path.realpath(path)] = path
    found: list[Found] = []
    for path in paths.values():
        data, problem = _read_json(path)
        if problem:
            report.warn(f"Claude Desktop config {shown(path)} {problem}; not checked")
            continue
        entry = _entry_of(data)
        if entry is not None:
            found.append(Found(f"Claude Desktop ({shown(path)})", None, entry))
    return found


def _is_windows_path(command: str) -> bool:
    return PureWindowsPath(command).is_absolute() and not PurePosixPath(command).is_absolute()


def _file_problem(s: Services, path: str, *, run: bool) -> str | None:
    target = Path(path)
    if not target.is_file():
        return "does not exist"
    if s.platform != "win32" and not os.access(target, os.X_OK if run else os.R_OK):
        return "is not executable" if run else "is not readable"
    return None


def _check_launcher(s: Services, report: Report, label: str, command: str) -> None:
    if _is_windows_path(command) and s.platform != "win32":
        report.info(f"{label}: launcher {shown(command)} is a Windows path; not checked from here")
    elif not (PurePosixPath(command).is_absolute() or _is_windows_path(command)):
        report.warn(
            f"{label}: launcher {shown(command)} is not an absolute path; it is resolved on the "
            "client's PATH, which doctor cannot see (A§9.2)"
        )
    elif (problem := _file_problem(s, command, run=True)) is not None:
        report.fail(f"{label}: launcher {shown(command)} {problem}")
    else:
        report.ok(f"{label}: launcher {shown(command)}")


def _check_constraints(s: Services, report: Report, label: str, args: list[str]) -> None:
    for index, arg in enumerate(args[:-1]):
        if arg != "--constraints":
            continue
        path = args[index + 1]
        if "${" in path:
            report.info(f"{label}: constraints path {shown(path)} is expanded by the client")
        elif not os.path.isabs(path):
            report.warn(f"{label}: constraints path {shown(path)} is not absolute")
        elif (problem := _file_problem(s, path, run=False)) is not None:
            report.fail(f"{label}: constraints file {shown(path)} {problem}")
        else:
            report.ok(f"{label}: constraints file {shown(path)}")


def _check_script(s: Services, report: Report, label: str, script: str, user: str | None) -> None:
    path = Path(script)
    if not path.is_absolute():
        report.fail(f"{label}: launcher script {shown(script)} is not an absolute path")
        return
    if any(c.isspace() for c in script):
        report.warn(f"{label}: the script path has whitespace; wsl.exe quoting is undocumented")
    try:
        info = path.lstat()
    except OSError:
        report.fail(f"{label}: launcher script {shown(script)} does not exist")
        return
    if not stat.S_ISREG(info.st_mode):
        report.fail(f"{label}: launcher script {shown(script)} is not a regular file")
        return
    report.ok(f"{label}: launcher script {shown(script)}")
    if posix():
        _check_script_security(report, label, path, info, user)
    if s.platform != "win32" and not os.access(path, os.X_OK):
        report.fail(f"{label}: launcher script {shown(script)} is not executable")
    _check_script_body(s, report, label, path)


def _check_script_security(
    report: Report, label: str, path: Path, info: os.stat_result, user: str | None
) -> None:
    uid = uid_of(user) if user else None
    if user is None:
        report.warn(f"{label}: the entry names no -u user; the script owner was not checked")
    elif uid is None:
        report.warn(
            f"{label}: user {shown(user)} is unknown here; the script owner was not checked"
        )
    elif info.st_uid != uid:
        report.warn(f"{label}: launcher script is owned by another user than {shown(user)} (T-11)")
    if writable_by_others(info):
        report.warn(f"{label}: launcher script is writable by group or others (T-11)")
    for problem in permission_problems(path.parent):
        report.warn(f"{label}: launcher script's directory: {problem} (T-11)")


def _check_script_body(s: Services, report: Report, label: str, path: Path) -> None:
    try:
        raw = _read_regular(path, DOCTOR_SCRIPT_MAX_BYTES + 1)
        lines = raw.decode("utf-8").splitlines()
        if len(raw) > DOCTOR_SCRIPT_MAX_BYTES or len(lines) != 2 or lines[0] != "#!/bin/sh":
            raise ValueError
        if not lines[1].startswith("exec "):
            raise ValueError
        argv = shlex.split(lines[1][len("exec ") :])
    except (OSError, ValueError):
        report.warn(f"{label}: launcher script is not `#!/bin/sh` and one `exec` line")
        return
    if not argv:
        report.warn(f"{label}: launcher script execs nothing")
        return
    _check_launcher(s, report, f"{label}: script", argv[0])
    _check_constraints(s, report, f"{label}: script", argv)


def _value_after(args: list[str], flag: str) -> str | None:
    if flag in args and args.index(flag) + 1 < len(args):
        return args[args.index(flag) + 1]
    return None


def _check_entry(s: Services, report: Report, found: Found) -> None:
    label = found.label
    command, args = found.entry.get("command"), found.entry.get("args", [])
    if not isinstance(command, str) or not isinstance(args, list):
        report.fail(f"{label}: the entry has no command or its args are not a list")
        return
    if not all(isinstance(a, str) for a in args):
        report.fail(f"{label}: the entry's args are not all strings")
        return
    env = found.entry.get("env")
    if isinstance(env, dict) and env:
        names = ", ".join(sorted(str(n) for n in env))
        report.warn(f"{label}: sets env ({shown(names)}); mailferret needs none (values not shown)")
    if PureWindowsPath(command).name.lower() == "wsl.exe":
        report.info(f"{label}: runs through wsl.exe")
        script = _value_after(args, "--exec")
        if script is None:
            report.fail(f"{label}: no --exec launcher script in the args")
        elif s.platform == "linux":
            _check_script(s, report, label, script, _value_after(args, "-u"))
        else:
            report.info(f"{label}: the Linux-side script {shown(script)} is not checked from here")
        return
    _check_launcher(s, report, label, command)
    _check_constraints(s, report, label, args)


def _remove_hint(found: Found) -> str:
    where = f" (run it in {shown(shlex.quote(found.where))})" if found.where else ""
    return f"`claude mcp remove {NAME} -s {found.scope}`{where}"


def _check_duplicates(
    report: Report, installs: list[PluginInstall], manual: list[Found], cwd: Path
) -> None:
    here = os.path.realpath(cwd)
    scopes = [f for f in manual if f.scope != "local" or os.path.realpath(f.where) == here]
    if installs and manual:
        ids = shown(", ".join(sorted({i.id for i in installs})))
        for found in manual:
            report.warn(
                f"{found.label} duplicates the installed plugin ({ids}): two servers and two "
                "tool sets, or, if its command and args are exactly the plugin's, it suppresses "
                "the plugin server and leaves only mcp__mailferret__* tools (A§9.5); remove it "
                f"with {_remove_hint(found)} or disable the plugin"
            )
    elif len(scopes) > 1:
        report.warn(
            f"{NAME} is registered in {len(scopes)} Claude Code scopes here: keep one "
            f"({', '.join(_remove_hint(f) for f in scopes)})"
        )


def check_registrations(s: Services, report: Report, desktop_config: tuple[Path, ...]) -> None:
    claude = lookup_tool(s, "claude", exe_only=True).path
    installs = detect_plugins(claude, s)
    for install in installs:
        enabled = {True: "yes", False: "no", None: "unknown"}[install.enabled]
        where = f" projectPath={shown(install.project_path)}" if install.project_path else ""
        report.info(
            f"plugin {shown(install.id)} scope={shown(install.scope)}{where} "
            f"enabled here={enabled}; its "
            "launcher uses the client's PATH, which only the doctor skill can observe (A§9.2)"
        )
    found = [*_claude_code(s, report), *_desktop(s, report, desktop_config)]
    for item in found:
        _check_entry(s, report, item)
    _check_duplicates(report, installs, [f for f in found if f.scope in _CLAUDE_CODE_SCOPES], s.cwd)
    if not installs and not found:
        report.info(
            "no mailferret registration was found in any client config; a plugin install is "
            "not visible to doctor, and that is fine"
        )
