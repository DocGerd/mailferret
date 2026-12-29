from __future__ import annotations

import os
import sys
import time
from collections.abc import Callable

import click

from mailferret.limits import APPROVE_QUIET_SECONDS


def under_agent() -> bool:
    return os.environ.get("CLAUDECODE") == "1" or "CLAUDE_CODE_CHILD_SESSION" in os.environ


def is_tty() -> bool:
    return sys.stdin.isatty()


def stdout_is_tty() -> bool:
    return sys.stdout.isatty()


def require_terminal() -> None:
    """Refused under the agent variables or off a TTY."""
    if under_agent():
        raise click.ClickException("refused inside Claude Code; run this in your own terminal")
    if not is_tty():
        raise click.ClickException("stdin is not a terminal; run this in your own terminal")


def require_one_terminal() -> None:
    """What ``approve`` shows must reach the terminal its answer is read from (T-26, T-31).

    On Windows a process has one console, and a stdout that is not it has no terminal size.
    """
    if sys.platform != "win32":
        try:
            read = os.fstat(sys.stdin.fileno())
            shown = os.fstat(sys.stdout.fileno())
        except (OSError, ValueError):
            raise click.ClickException("cannot check the terminal; nothing changed") from None
        if (read.st_dev, read.st_rdev) != (shown.st_dev, shown.st_rdev):
            raise click.ClickException(
                "stdin and stdout are different terminals; run this in your own terminal"
            )


def discard_pending_input() -> None:
    """Drop what the terminal holds unread, an unterminated line included; raises OSError."""
    if sys.platform == "win32":
        import msvcrt

        while msvcrt.kbhit():
            msvcrt.getwch()
    else:
        import termios

        try:
            termios.tcflush(sys.stdin.fileno(), termios.TCIFLUSH)
        except termios.error as exc:  # not an OSError
            raise OSError(str(exc)) from None


def input_pending() -> bool:
    """Whether input waits to be read; on POSIX only a finished line shows. Raises OSError."""
    if sys.platform == "win32":
        import msvcrt

        return bool(msvcrt.kbhit())
    else:
        import select

        return bool(select.select([sys.stdin.fileno()], [], [], 0)[0])


def _require_quiet(lead_in: Callable[[], None] | None) -> None:
    """Input typed or pasted before the question never answers it (T-31, L-103)."""
    try:
        discard_pending_input()
        if lead_in is not None:
            lead_in()
            sys.stdout.flush()
        time.sleep(APPROVE_QUIET_SECONDS)
        arrived = input_pending()
        # Again: an unfinished line is not "pending", and a later Enter would send it.
        discard_pending_input()
    except (OSError, ValueError):
        raise click.ClickException("cannot discard typed-ahead input; nothing changed") from None
    if arrived:
        raise click.ClickException(
            "input arrived before the question; nothing changed. "
            "Run it again and answer after the question appears"
        )


def ask(prompt: str, lead_in: Callable[[], None] | None = None) -> bool:
    """A yes/no question on stdout, default No. ``lead_in`` prints what stands directly above it."""
    _require_quiet(lead_in)
    while True:
        # Not as input()'s prompt: that goes to stderr, which may be redirected.
        click.echo(f"{prompt} [y/N]: ", nl=False)
        answer = click.prompt("", default="", show_default=False, prompt_suffix="")
        answer = answer.lower().strip()
        if answer in ("y", "yes"):
            return True
        if answer in ("", "n", "no"):
            return False
        click.echo("Error: invalid input")


def confirm(prompt: str) -> None:
    _require_quiet(None)
    if not click.confirm(prompt, default=False):
        raise click.ClickException("nothing changed")
