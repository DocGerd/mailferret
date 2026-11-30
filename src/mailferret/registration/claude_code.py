"""`register claude-code`: Claude Code owns its files, so it is driven through its CLI."""

from __future__ import annotations

import json
import os
import shlex

from mailferret.registration.discovery import Scope, claude_code_scope_file
from mailferret.registration.files import RegistrationError, backup_file
from mailferret.registration.launch import (
    install_constraints,
    prepare_data_dir,
    select_launch,
)
from mailferret.registration.plugin import describe, detect_plugins
from mailferret.registration.runtime import Services, plain

NAME = "mailferret"
_ERROR_CHARS = 300


class PluginPresentError(RegistrationError):
    """The plugin is installed and `--force` was not given."""


def register_claude_code(
    s: Services, *, scope: Scope, print_only: bool = False, force: bool = False
) -> list[str]:
    found = s.which("claude")
    claude = os.path.abspath(found) if found else None
    installs = detect_plugins(claude, s)
    notes = describe(installs) if installs else []
    if installs and not force and not print_only:
        raise PluginPresentError("\n".join([*notes, "Re-run with --force to register anyway."]))

    launch = select_launch(s, print_only=print_only)
    entry = {"type": "stdio", "command": launch.command, "args": list(launch.args)}
    argv = [claude or "claude", "mcp", "add-json", "--scope", scope, NAME, json.dumps(entry)]
    out = [*notes]
    if print_only or claude is None:
        if claude is None and not print_only:
            out.append("The claude CLI was not found; printing the command instead.")
        out.append(shlex.join(argv))
        if launch.constraints is not None:
            out.append(f"Constraints file copied by a real run: {launch.constraints}")
        return out

    if launch.constraints is not None:
        prepare_data_dir(launch.constraints.parent)
        install_constraints(launch.constraints)
    scope_file = claude_code_scope_file(scope, s.home, s.cwd)
    if scope_file.exists():
        out.append(f"Backup: {backup_file(scope_file)}")
    result = s.run(argv, s.cwd)
    if result.returncode != 0:
        detail = plain(result.stderr.strip() or result.stdout.strip())[:_ERROR_CHARS]
        raise RegistrationError(f"claude mcp add-json failed (exit {result.returncode}): {detail}")
    out.append(f"Registered {NAME!r} with Claude Code (scope {scope}).")
    return out
