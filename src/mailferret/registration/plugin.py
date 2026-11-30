"""Detect installed mailferret plugins (A§9.5, V4 item 6)."""

from __future__ import annotations

import json
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mailferret.registration.files import RegistrationError
from mailferret.registration.runtime import Services, plain

PREFIX = "mailferret@"


@dataclass(frozen=True)
class PluginInstall:
    id: str
    scope: str
    project_path: str | None = None
    enabled: bool | None = None


def _install(item: Any, scope_fallback: str = "unknown") -> PluginInstall | None:
    if not isinstance(item, dict):
        return None
    pid = item.get("id")
    if not isinstance(pid, str) or not pid.startswith(PREFIX) or pid.endswith("@builtin"):
        return None
    scope = item.get("scope")
    path = item.get("projectPath")
    enabled = item.get("enabled")
    return PluginInstall(
        pid,
        scope if isinstance(scope, str) else scope_fallback,
        path if isinstance(path, str) else None,
        enabled if isinstance(enabled, bool) else None,
    )


def _from_list(text: str) -> list[PluginInstall] | None:
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, list):
        return None
    return [i for item in data if (i := _install(item)) is not None]


def _from_record(path: Path) -> list[PluginInstall]:
    try:
        data = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError, RecursionError):
        return []
    plugins = data.get("plugins") if isinstance(data, dict) else None
    if not isinstance(plugins, dict):
        return []
    found: list[PluginInstall] = []
    for pid, entries in plugins.items():
        for entry in entries if isinstance(entries, list) else []:
            if isinstance(entry, dict) and (i := _install({**entry, "id": pid})) is not None:
                found.append(i)
    return found


def detect_plugins(claude: str | None, s: Services) -> list[PluginInstall]:
    if claude:
        try:
            result = s.run([claude, "plugin", "list", "--json"], s.cwd)
        except RegistrationError:
            result = None
        if result is not None and result.returncode == 0:
            listed = _from_list(result.stdout)
            if listed is not None:
                return listed
    return _from_record(s.home / ".claude" / "plugins" / "installed_plugins.json")


def describe(installs: list[PluginInstall]) -> list[str]:
    lines = ["The mailferret plugin is installed:"]
    for i in installs:
        enabled = {True: "yes", False: "no", None: "unknown"}[i.enabled]
        where = f" projectPath={plain(i.project_path)}" if i.project_path else ""
        lines.append(f"  {plain(i.id)}  scope={plain(i.scope)}{where}  enabled here={enabled}")
    lines += [
        "`enabled` is per directory (the current directory's settings), not per install.",
        "A manual `mailferret` entry beside it starts a second server and a second tool set"
        " (mcp__mailferret__* beside mcp__plugin_mailferret_mailferret__*).",
        "To avoid the duplicate, disable or uninstall the plugin:",
    ]
    ids = sorted({i.id for i in installs})
    lines += [f"  claude plugin disable {shlex.quote(plain(pid))}" for pid in ids]
    for i in installs:
        scope = f" -s {shlex.quote(plain(i.scope))}" if i.scope != "unknown" else ""
        lines.append(f"  claude plugin uninstall {shlex.quote(plain(i.id))}{scope}")
    return lines
