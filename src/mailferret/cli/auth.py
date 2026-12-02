from __future__ import annotations

import getpass
import os
import sys
import threading
from pathlib import Path

import click

from mailferret.auth import AuthMarkers
from mailferret.cli.context import (
    Resolved,
    config_option,
    deps_of,
    load_config,
    make_backend,
    resolve,
)
from mailferret.credentials import (
    CredentialBackend,
    CredentialError,
    CredentialRejected,
    Secret,
    accept_output,
    validate_new_secret,
)
from mailferret.credentials.bindings import remove_binding, write_binding
from mailferret.limits import AUTH_STDIN_SECONDS

REFUSED = "that secret cannot be stored (empty, multi-line, NUL, not UTF-8 or too long)"


def _under_agent() -> bool:
    return os.environ.get("CLAUDECODE") == "1" or "CLAUDE_CODE_CHILD_SESSION" in os.environ


def _is_tty() -> bool:
    return sys.stdin.isatty()


def _read_fd(fd: int, limit: int, timeout: float) -> bytes:
    """Read at most ``limit + 1`` bytes within ``timeout``; a blocked daemon thread is left behind.

    The thread reads the raw descriptor: a daemon thread blocked in a ``BufferedReader`` aborts
    the interpreter at exit.
    """
    buffer = bytearray()
    failures: list[OSError] = []

    def pump() -> None:
        try:
            while len(buffer) <= limit:
                chunk = os.read(fd, limit + 1 - len(buffer))
                if not chunk:
                    return
                buffer.extend(chunk)
        except OSError as exc:
            failures.append(exc)

    thread = threading.Thread(target=pump, daemon=True)
    thread.start()
    thread.join(timeout)
    if thread.is_alive():
        raise click.ClickException("timed out waiting for the password on stdin; nothing stored")
    if failures:
        raise click.ClickException("cannot read stdin")
    return bytes(buffer)


def _is_utf8(body: bytes) -> bool:
    try:
        body.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def _refusal(body: bytes | None, limit: int, truncated: bool = False) -> click.ClickException:
    """Name the one rule a refused secret broke; ``body`` is ``None`` when it has no UTF-8 form."""
    reason = None
    if truncated:
        reason = "it is too long"
    elif body is None or not _is_utf8(body):
        reason = "it is not valid UTF-8"
    elif len(body) + 1 > limit:
        reason = "it is too long"
    elif not body:
        reason = "it is empty"
    elif b"\0" in body:
        reason = "it contains a NUL byte"
    elif b"\r" in body or b"\n" in body:
        reason = "it spans more than one line"
    if reason is None:
        return click.ClickException(REFUSED)
    return click.ClickException(f"that secret cannot be stored: {reason}; nothing stored")


def read_stdin(limit: int, timeout: float = AUTH_STDIN_SECONDS) -> Secret:
    stream = sys.stdin.buffer
    try:
        fd = stream.fileno()
    except (OSError, ValueError):
        raw = stream.read(limit + 1)
    else:
        raw = _read_fd(fd, limit, timeout)
    try:
        if len(raw) > limit:
            raise CredentialRejected from None
        return validate_new_secret(accept_output(raw), limit)
    except CredentialRejected:
        ending = b"\r\n" if raw.endswith(b"\r\n") else b"\n"
        body = raw.removesuffix(ending)
        raise _refusal(body, limit, len(raw) > limit) from None


def prompt_secret(limit: int) -> Secret:
    first = getpass.getpass("Password: ")
    if getpass.getpass("Repeat: ") != first:
        raise click.ClickException("the two entries differ; nothing stored")
    try:
        return validate_new_secret(first, limit)
    except CredentialRejected:
        try:
            body: bytes | None = first.encode("utf-8")
        except UnicodeEncodeError:
            body = None
        raise _refusal(body, limit) from None


def check_channel(use_stdin: bool, account: str | None = None) -> None:
    if use_stdin:
        if _under_agent():
            command = (
                f"`mailferret auth set {account}`" if account else "the command without --stdin"
            )
            raise click.ClickException(
                "--stdin is refused in agent sessions (Claude Code or other agents; "
                "CLAUDECODE or CLAUDE_CODE_CHILD_SESSION is set); "
                f"run {command} in your own terminal and type the password at the prompt"
            )
        if _is_tty():
            raise click.ClickException(
                "--stdin is refused on a terminal, which would echo the password; "
                "run without --stdin to get the hidden prompt"
            )
    elif not _is_tty():
        raise click.ClickException(
            "stdin is not a terminal; run this in your own terminal (or pass --stdin)"
        )


def unbind(data_dir: Path, info: Resolved, command: bool, reason: str = "") -> None:
    """A write that did not read back leaves no binding; a keyring entry is not ours to delete.

    A binding that cannot be removed is reported, with ``reason`` first when given.
    """
    if not command:
        return
    try:
        remove_binding(data_dir, info.key)
    except CredentialError:
        text = (
            f"the binding for {info.account_id} could not be removed; "
            "check the data directory and run `mailferret doctor`"
        )
        raise click.ClickException(f"{reason}; {text}" if reason else text) from None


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
        unbind(data_dir, info, command, str(exc))
        raise click.ClickException(str(exc)) from None
    if stored != secret:
        failure = "the stored value did not read back; run `mailferret doctor`"
        unbind(data_dir, info, command, failure)
        raise click.ClickException(failure)


def bind_existing(backend: CredentialBackend, data_dir: Path, info: Resolved) -> None:
    """A get-only command account: the user's own tool stores the secret; bind it once it reads."""
    terminal_gate(
        f"Bind {info.account_id} ({info.key.login}@{info.key.host}) to the secret its command "
        "returns and allow a login?"
    )
    try:
        data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    except OSError:
        raise click.ClickException("cannot create the data directory") from None
    try:
        write_binding(data_dir, info.key)
        backend.get(info.key)
    except CredentialError as exc:
        unbind(data_dir, info, True, str(exc))
        raise click.ClickException(str(exc)) from None


def clear_markers(markers: AuthMarkers, info: Resolved, *, saved: str = "") -> None:
    """``saved``: what already happened, so only the marker clear is pending."""
    try:
        markers.clear(info.key)
        remaining = markers.blocked(info.key)
    except OSError:
        remaining = "rejected"
    if remaining == "indeterminate":
        raise click.ClickException(
            f"{saved}a login attempt for {info.account_id} is in progress or paused; wait for it "
            f"to end, then run `mailferret auth retry {info.account_id}`"
        )
    if remaining is not None:
        raise click.ClickException(
            f"could not clear the login markers for {info.account_id}; check the data directory"
        )


@click.group()
def auth() -> None:
    """Store credentials and clear login markers."""


@auth.command("set")
@click.argument("account")
@click.option(
    "--stdin",
    "use_stdin",
    is_flag=True,
    help="Read the password from a pipe or file (refused on a terminal; time-bounded).",
)
@config_option
@click.pass_context
def set_secret(ctx: click.Context, account: str, use_stdin: bool, config_path: Path | None) -> None:
    """Store the password for ACCOUNT and clear its login markers."""
    config = load_config(config_path)
    info = resolve(config, account)
    check_channel(use_stdin, account)
    deps = deps_of(ctx)
    limits = config.limits.resolve()
    data_dir = deps.directory()
    backend = make_backend(deps.backend_factory, account, info, data_dir, limits)
    command = info.account.credential_backend == "command"
    get_only = command and (
        info.account.credential_command is None or info.account.credential_command.set is None
    )
    if get_only and use_stdin:
        raise click.ClickException(
            f"the secret of {account} is stored by its own command, so --stdin does not apply; "
            f"run `mailferret auth set {account}` in your own terminal without it"
        )
    if get_only:
        bind_existing(backend, data_dir, info)
    else:
        limit = limits.credential_command_output_bytes
        if not use_stdin:
            click.echo(
                f"Account {account}: the password is bound to the login "
                f"{info.key.login}@{info.key.host}.",
                err=True,
            )
        secret = read_stdin(limit) if use_stdin else prompt_secret(limit)
        store_secret(backend, data_dir, info, secret, command)
    clear_markers(
        AuthMarkers(data_dir, pause_seconds=limits.auth_pause_seconds),
        info,
        saved="the credential was bound; " if get_only else "the secret was stored; ",
    )
    click.echo(f"{'Bound' if get_only else 'Stored'} the credential for {account}.")


@auth.command("retry")
@click.argument("account")
@config_option
@click.pass_context
def retry(ctx: click.Context, account: str, config_path: Path | None) -> None:
    """Allow one more login for ACCOUNT.

    Use it after changing the secret outside mailferret.
    """
    config = load_config(config_path)
    info = resolve(config, account)
    terminal_gate(f"Allow one more login attempt for {account}?")
    pause = config.limits.resolve().auth_pause_seconds
    clear_markers(AuthMarkers(deps_of(ctx).directory(), pause_seconds=pause), info)
    click.echo(f"Cleared the login markers for {account}; the next tool call logs in once.")
