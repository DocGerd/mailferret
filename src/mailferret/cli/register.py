from __future__ import annotations

from pathlib import Path

import click

from mailferret.cli.context import deps_of, require_existing_config
from mailferret.registration import RegistrationError, VerificationError
from mailferret.registration.claude_code import NotRegisteredError, register_claude_code
from mailferret.registration.desktop import register_claude_desktop
from mailferret.registration.discovery import Scope
from mailferret.registration.runtime import Services

_PRINT = click.option("--print", "print_only", is_flag=True, help="Show the entry; change nothing.")


def _services(ctx: click.Context) -> Services:
    found = ctx.find_object(Services)
    return found if found is not None else Services(data_dir=deps_of(ctx).directory())


def _check_env_config(s: Services) -> None:
    require_existing_config(None, s.env, flag=False)


@click.group()
def register() -> None:
    """Register mailferret with an MCP client."""


@register.command("claude-code")
@click.option(
    "--scope",
    type=click.Choice(["user", "project", "local"]),
    default="user",
    show_default=True,
    help="Where `claude mcp add-json` stores the entry.",
)
@_PRINT
@click.option(
    "--force", is_flag=True, help="Register even though the mailferret plugin is installed."
)
@click.pass_context
def claude_code(ctx: click.Context, scope: Scope, print_only: bool, force: bool) -> None:
    """Add mailferret to Claude Code.

    Runs `claude mcp add-json`, which owns its own file format.
    """
    s = _services(ctx)
    _check_env_config(s)
    if scope == "project":
        click.echo(
            "warning: project scope writes machine-specific absolute paths into a file that is "
            "usually committed and shared (.mcp.json); use --scope user or --scope local instead.",
            err=True,
        )
    try:
        lines = register_claude_code(
            s, scope=scope, print_only=print_only, force=force, announce=click.echo
        )
    except NotRegisteredError as exc:
        click.echo("\n".join(exc.lines))
        raise click.ClickException(str(exc)) from None
    except RegistrationError as exc:
        raise click.ClickException(str(exc)) from None
    click.echo("\n".join(lines))


@register.command("claude-desktop")
@click.option(
    "--desktop-config",
    type=click.Path(dir_okay=False, path_type=Path),
    help="Config file to edit; required for an MSIX install or when none is found.",
)
@_PRINT
@click.option("--force", is_flag=True, help="Replace a different existing mailferret entry.")
@click.pass_context
def claude_desktop(
    ctx: click.Context, desktop_config: Path | None, print_only: bool, force: bool
) -> None:
    """Add mailferret to Claude Desktop.

    From WSL it edits the Windows-side config.
    """
    s = _services(ctx)
    _check_env_config(s)
    try:
        lines = register_claude_desktop(
            s,
            desktop_config=desktop_config,
            print_only=print_only,
            force=force,
            announce=click.echo,
        )
    except RegistrationError as exc:
        raise click.ClickException(str(exc)) from None
    except VerificationError as exc:
        where = f"; the previous file is at {exc.backup}" if exc.backup else ""
        raise click.ClickException(f"{exc}{where}") from None
    click.echo("\n".join(lines))
