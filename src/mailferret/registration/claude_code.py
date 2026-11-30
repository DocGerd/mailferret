"""`register claude-code`: Claude Code owns its files, so it is driven through its CLI."""

from __future__ import annotations

import json
import shlex
from collections.abc import Callable

from mailferret.limits import REGISTER_ERROR_CHARS
from mailferret.registration.discovery import Scope, claude_code_scope_file
from mailferret.registration.files import RegistrationError, backup_file
from mailferret.registration.launch import (
    install_constraints,
    prepare_data_dir,
    select_launch,
)
from mailferret.registration.plugin import describe, detect_plugins
from mailferret.registration.runtime import Services, find_tool, plain

NAME = "mailferret"


class PluginPresentError(RegistrationError):
    """The plugin is installed and `--force` was not given."""


def register_claude_code(
    s: Services,
    *,
    scope: Scope,
    print_only: bool = False,
    force: bool = False,
    announce: Callable[[str], None] | None = None,
) -> list[str]:
    claude = find_tool(s, "claude", exe_only=True)
    installs = detect_plugins(claude, s)
    notes = describe(installs) if installs else []
    if installs and not force and not print_only:
        raise PluginPresentError("\n".join([*notes, "Re-run with --force to register anyway."]))

    print_only = print_only or claude is None
    launch = select_launch(s, print_only=print_only)
    entry = {"type": "stdio", "command": launch.command, "args": list(launch.args)}
    argv = [claude or "claude", "mcp", "add-json", "--scope", scope, NAME, json.dumps(entry)]
    out = [*notes]
    if print_only:
        if claude is None:
            out.append(
                "No claude CLI was run (not found, or on Windows not a claude.exe); "
                "printing the command instead."
            )
        out.append(shlex.join(argv))
        if s.platform == "win32":
            out.append("The quoting above is for POSIX shells; quote the JSON for your own shell.")
        if launch.constraints is not None:
            out.append(f"Constraints file (copied by a real run): {launch.constraints}")
        return out

    command_line = f"Server command: {shlex.join(launch.argv)}"
    if announce is not None:
        announce(command_line)
    else:
        out.append(command_line)
    if launch.constraints is not None:
        prepare_data_dir(launch.constraints.parent)
        install_constraints(launch.constraints)
    scope_file = claude_code_scope_file(scope, s.home, s.cwd)
    if scope_file.exists():
        out.append(f"Backup: {backup_file(scope_file)}")
    result = s.run(argv, s.cwd)
    if result.returncode != 0:
        detail = plain(result.stderr.strip() or result.stdout.strip())[:REGISTER_ERROR_CHARS]
        raise RegistrationError(f"claude mcp add-json failed (exit {result.returncode}): {detail}")
    out.append(f"Registered {NAME!r} with Claude Code (scope {scope}).")
    return out
