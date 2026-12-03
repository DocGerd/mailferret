"""`register claude-code`: Claude Code owns its files, so it is driven through its CLI."""

from __future__ import annotations

import json
import shlex
from collections.abc import Callable

from mailferret.limits import REGISTER_ERROR_CHARS
from mailferret.registration.discovery import Scope, claude_code_scope_file
from mailferret.registration.files import RegistrationError, backup_file, prune_backups
from mailferret.registration.launch import (
    install_constraints,
    prepare_data_dir,
    refuse_dangling_symlink,
    select_launch,
)
from mailferret.registration.plugin import describe, detect_plugins
from mailferret.registration.runtime import ProcessError, Services, lookup_tool, plain

NAME = "mailferret"


class PluginPresentError(RegistrationError):
    """The plugin is installed and `--force` was not given."""


class NotRegisteredError(RegistrationError):
    """Nothing was registered; `lines` is what to show first (a full absolute command)."""

    def __init__(self, message: str, lines: list[str]) -> None:
        super().__init__(message)
        self.lines = lines


def register_claude_code(
    s: Services,
    *,
    scope: Scope,
    print_only: bool = False,
    force: bool = False,
    announce: Callable[[str], None] | None = None,
) -> list[str]:
    cli = lookup_tool(s, "claude", exe_only=True)
    claude = cli.path
    installs = detect_plugins(claude, s)
    notes = describe(installs) if installs else []
    if installs and not force and not print_only:
        raise PluginPresentError("\n".join([*notes, "Re-run with --force to register anyway."]))

    launch = select_launch(s, print_only=print_only)
    entry = {"type": "stdio", "command": launch.command, "args": list(launch.args)}
    argv = [claude or "claude", "mcp", "add-json", "--scope", scope, NAME, json.dumps(entry)]
    out = [*notes]
    if print_only:
        out.append(shlex.join(argv))
        if s.platform == "win32":
            out.append("The quoting above is for POSIX shells; quote the JSON for your own shell.")
        if not launch.absolute:
            out.append(
                "Nothing is registered and this launcher is not an absolute path: a real run "
                "needs uvx or a persistent mailferret install."
            )
        if launch.constraints is not None:
            out.append(f"Constraints file (copied by a real run): {launch.constraints}")
        return out

    command_line = f"Server command: {shlex.join(launch.argv)}"
    if announce is not None:
        announce(command_line)
    else:
        out.append(command_line)
    if launch.constraints is not None:
        refuse_dangling_symlink(s.data_dir)
        prepare_data_dir(launch.constraints.parent)
        install_constraints(launch.constraints)
    if claude is None:
        why = f"found but not used: {cli.excluded}" if cli.excluded else "not found"
        shown = [*out, shlex.join(argv)]
        if s.platform == "win32":
            shown.append(
                "The quoting above is for POSIX shells; quote the JSON for your own shell."
            )
        raise NotRegisteredError(
            f"nothing was registered: the claude CLI was {why}. Run the command above yourself",
            shown,
        )
    scope_file = claude_code_scope_file(scope, s.home, s.cwd)
    try:
        scope_file.stat()
        present = True
    except FileNotFoundError:
        present = False
    except OSError as exc:
        raise RegistrationError(f"cannot inspect {scope_file.name}: {type(exc).__name__}") from None
    backup = backup_file(scope_file) if present and scope != "project" else None
    if backup is not None:
        out.append(f"Backup: {backup}")
    try:
        result = s.run(argv, s.cwd)
    except ProcessError as exc:
        kept = f"; backup: {backup}" if backup is not None else ""
        raise RegistrationError(
            f"claude mcp add-json did not finish ({exc}); {scope_file.name} may have changed{kept}"
        ) from None
    if result.returncode != 0:
        detail = plain(result.stderr.strip() or result.stdout.strip())[:REGISTER_ERROR_CHARS]
        hint = ""
        if "already exists" in detail:
            hint = (
                f"; to replace it run `claude mcp remove {NAME} --scope {scope}` and register again"
            )
        raise RegistrationError(
            f"claude mcp add-json failed (exit {result.returncode}): {detail}{hint}"
        )
    if backup is not None:
        prune_backups(scope_file, keep=backup)
    out.append(f"Registered {NAME!r} with Claude Code (scope {scope}).")
    out.append("Next: restart Claude Code or run /mcp, then run `mailferret doctor`.")
    return out
