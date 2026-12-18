from __future__ import annotations

import os
import sys

import click


def under_agent() -> bool:
    return os.environ.get("CLAUDECODE") == "1" or "CLAUDE_CODE_CHILD_SESSION" in os.environ


def is_tty() -> bool:
    return sys.stdin.isatty()


def require_terminal() -> None:
    """Refused under the agent variables or off a TTY."""
    if under_agent():
        raise click.ClickException("refused inside Claude Code; run this in your own terminal")
    if not is_tty():
        raise click.ClickException("stdin is not a terminal; run this in your own terminal")


def confirm(prompt: str) -> None:
    if not click.confirm(prompt, default=False):
        raise click.ClickException("nothing changed")
