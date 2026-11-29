from __future__ import annotations

import getpass
import os
import sys
from pathlib import Path

import click

from mailferret.auth import AuthMarkers
from mailferret.cli.context import Resolved, config_option, deps_of, load_config, resolve
from mailferret.credentials import (
    CredentialError,
    CredentialRejected,
    Secret,
    accept_output,
    validate_new_secret,
)

REFUSED = "that secret cannot be stored (empty, multi-line, NUL, not UTF-8 or too long)"


def _under_agent() -> bool:
    return os.environ.get("CLAUDECODE") == "1" or bool(os.environ.get("CLAUDE_CODE_CHILD_SESSION"))


def _is_tty() -> bool:
    return sys.stdin.isatty()


def _read_stdin(limit: int) -> Secret:
    raw = sys.stdin.buffer.read(limit + 1)
    try:
        if len(raw) > limit:
            raise CredentialRejected from None
        return validate_new_secret(accept_output(raw), limit)
    except CredentialRejected:
        raise click.ClickException(REFUSED) from None


def _prompt(limit: int) -> Secret:
    first = getpass.getpass("Password: ")
    if getpass.getpass("Repeat: ") != first:
        raise click.ClickException("the two entries differ; nothing stored")
    try:
        return validate_new_secret(first, limit)
    except CredentialRejected:
        raise click.ClickException(REFUSED) from None


def _check_channel(use_stdin: bool) -> None:
    if use_stdin:
        if _under_agent():
            raise click.ClickException(
                "--stdin is refused inside Claude Code; run `mailferret auth set` in your own "
                "terminal and type the password at the prompt"
            )
    elif not _is_tty():
        raise click.ClickException(
            "stdin is not a terminal; run this in your own terminal (or pass --stdin)"
        )


def _check_can_set(info: Resolved) -> None:
    command = info.account.credential_command
    if info.account.credential_backend == "command" and (command is None or command.set is None):
        raise click.ClickException(
            f"account {info.account_id} has no credential_command.set; store the secret "
            "with your own tool"
        )


def _clear(markers: AuthMarkers, info: Resolved) -> None:
    try:
        markers.clear(info.key)
    except OSError:
        raise click.ClickException(
            f"could not clear the login markers for {info.account_id}; check the data directory"
        ) from None


@click.group()
def auth() -> None:
    """Store credentials and clear login markers."""


@auth.command("set")
@click.argument("account")
@click.option("--stdin", "use_stdin", is_flag=True, help="Read the password from stdin.")
@config_option
@click.pass_context
def set_secret(ctx: click.Context, account: str, use_stdin: bool, config_path: Path | None) -> None:
    """Store the password for ACCOUNT and clear its login markers."""
    _check_channel(use_stdin)
    config = load_config(config_path)
    info = resolve(config, account)
    _check_can_set(info)
    deps = deps_of(ctx)
    limits = config.limits.resolve()
    limit = limits.credential_command_output_bytes
    secret = _read_stdin(limit) if use_stdin else _prompt(limit)
    data_dir = deps.directory()
    backend = deps.backend_factory(account, info.account, data_dir, limits)
    try:
        backend.set(info.key, secret)
        stored = backend.get(info.key)
    except CredentialError as exc:
        raise click.ClickException(str(exc)) from None
    if stored != secret:
        raise click.ClickException("the stored value did not read back; run `mailferret doctor`")
    _clear(AuthMarkers(data_dir, pause_seconds=limits.auth_pause_seconds), info)
    click.echo(f"Stored the credential for {account}.")


@auth.command("retry")
@click.argument("account")
@config_option
@click.pass_context
def retry(ctx: click.Context, account: str, config_path: Path | None) -> None:
    """Allow one more login for ACCOUNT after changing its secret outside mailferret."""
    config = load_config(config_path)
    info = resolve(config, account)
    pause = config.limits.resolve().auth_pause_seconds
    _clear(AuthMarkers(deps_of(ctx).directory(), pause_seconds=pause), info)
    click.echo(f"Cleared the login markers for {account}; the next tool call logs in once.")
