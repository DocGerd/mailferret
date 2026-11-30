from __future__ import annotations

import contextlib
import getpass
import os
import sys
from pathlib import Path

import click

from mailferret.auth import AuthMarkers
from mailferret.cli.context import Resolved, config_option, deps_of, load_config, resolve
from mailferret.credentials import (
    CredentialBackend,
    CredentialError,
    CredentialRejected,
    Secret,
    accept_output,
    validate_new_secret,
)
from mailferret.credentials.bindings import remove_binding, write_binding

REFUSED = "that secret cannot be stored (empty, multi-line, NUL, not UTF-8 or too long)"


def _under_agent() -> bool:
    return os.environ.get("CLAUDECODE") == "1" or "CLAUDE_CODE_CHILD_SESSION" in os.environ


def _is_tty() -> bool:
    return sys.stdin.isatty()


def read_stdin(limit: int) -> Secret:
    raw = sys.stdin.buffer.read(limit + 1)
    try:
        if len(raw) > limit:
            raise CredentialRejected from None
        return validate_new_secret(accept_output(raw), limit)
    except CredentialRejected:
        raise click.ClickException(REFUSED) from None


def prompt_secret(limit: int) -> Secret:
    first = getpass.getpass("Password: ")
    if getpass.getpass("Repeat: ") != first:
        raise click.ClickException("the two entries differ; nothing stored")
    try:
        return validate_new_secret(first, limit)
    except CredentialRejected:
        raise click.ClickException(REFUSED) from None


def check_channel(use_stdin: bool) -> None:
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


def unbind(data_dir: Path, info: Resolved, command: bool) -> None:
    """A write that did not read back leaves no binding; a keyring entry is not ours to delete."""
    if command:
        with contextlib.suppress(CredentialError):
            remove_binding(data_dir, info.key)


def terminal_gate(prompt: str) -> None:
    """Clearing a rejection is terminal-only: refused under the agent variables or off a TTY."""
    if _under_agent():
        raise click.ClickException("refused inside Claude Code; run this in your own terminal")
    if not _is_tty():
        raise click.ClickException("stdin is not a terminal; run this in your own terminal")
    if not click.confirm(prompt, default=False):
        raise click.ClickException("nothing changed")


def store_secret(
    backend: CredentialBackend, data_dir: Path, info: Resolved, secret: Secret, command: bool
) -> None:
    """Write the secret and read it back; a write that does not read back leaves no binding."""
    try:
        backend.set(info.key, secret)
        stored = backend.get(info.key)
    except CredentialError as exc:
        unbind(data_dir, info, command)
        raise click.ClickException(str(exc)) from None
    if stored != secret:
        unbind(data_dir, info, command)
        raise click.ClickException("the stored value did not read back; run `mailferret doctor`")


def bind_existing(backend: CredentialBackend, data_dir: Path, info: Resolved) -> None:
    """A get-only command account: the user's own tool stores the secret; bind it once it reads."""
    terminal_gate(f"Bind {info.account_id} to the secret its command returns and allow a login?")
    try:
        data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    except OSError:
        raise click.ClickException("cannot create the data directory") from None
    try:
        write_binding(data_dir, info.key)
        backend.get(info.key)
    except CredentialError as exc:
        unbind(data_dir, info, True)
        raise click.ClickException(str(exc)) from None


def clear_markers(markers: AuthMarkers, info: Resolved) -> None:
    try:
        markers.clear(info.key)
        cleared = markers.blocked(info.key) is None
    except OSError:
        cleared = False
    if not cleared:
        raise click.ClickException(
            f"could not clear the login markers for {info.account_id}; check the data directory"
        )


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
    check_channel(use_stdin)
    config = load_config(config_path)
    info = resolve(config, account)
    deps = deps_of(ctx)
    limits = config.limits.resolve()
    data_dir = deps.directory()
    backend = deps.backend_factory(account, info.account, data_dir, limits)
    command = info.account.credential_backend == "command"
    get_only = command and (
        info.account.credential_command is None or info.account.credential_command.set is None
    )
    if get_only:
        bind_existing(backend, data_dir, info)
    else:
        limit = limits.credential_command_output_bytes
        secret = read_stdin(limit) if use_stdin else prompt_secret(limit)
        store_secret(backend, data_dir, info, secret, command)
    clear_markers(AuthMarkers(data_dir, pause_seconds=limits.auth_pause_seconds), info)
    click.echo(f"{'Bound' if get_only else 'Stored'} the credential for {account}.")


@auth.command("retry")
@click.argument("account")
@config_option
@click.pass_context
def retry(ctx: click.Context, account: str, config_path: Path | None) -> None:
    """Allow one more login for ACCOUNT after changing its secret outside mailferret."""
    config = load_config(config_path)
    info = resolve(config, account)
    terminal_gate(f"Allow one more login attempt for {account}?")
    pause = config.limits.resolve().auth_pause_seconds
    clear_markers(AuthMarkers(deps_of(ctx).directory(), pause_seconds=pause), info)
    click.echo(f"Cleared the login markers for {account}; the next tool call logs in once.")
