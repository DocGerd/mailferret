"""``setup``: add an account from a preset or by hand, store its secret, test it read-only.

The secret rules are ``auth set``'s (T-20): TTY or ``--stdin``, refused under the agent
variables, validated before any spawn (T-02). The test is one login and an EXAMINE of the
INBOX through the guarded session (R§9); a failed login is never retried (T-16).
"""

from __future__ import annotations

import re
import shlex
import shutil
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import click
from pydantic import ValidationError

from mailferret.auth import AuthError, AuthMarkers
from mailferret.cli.auth import (
    bind_existing,
    check_channel,
    clear_markers,
    prompt_secret,
    read_stdin,
    store_secret,
    unbind,
)
from mailferret.cli.context import (
    Resolved,
    backend_error,
    config_option,
    deps_of,
    load_config,
    make_backend,
    resolve,
)
from mailferret.config import Account, Config, ConfigError, write
from mailferret.config.schema import ACCOUNT_ID_PATTERN, ACCOUNT_ID_RULE, DEFAULT_PORTS
from mailferret.credentials import CredentialBackend, CredentialError
from mailferret.credentials.recipe import GPG_OPTS, is_pass_recipe
from mailferret.credentials.registry import BackendSelectionError
from mailferret.credentials.wsl import is_wsl
from mailferret.imap import ConnectError, SessionError
from mailferret.providers import BackendFactory, ProviderError, resolve_presets
from mailferret.providers.presets import login_problem
from mailferret.server.errors import ToolFailure
from mailferret.server.runtime import build_runtime

MANUAL = "none"
DEFAULT_PRESET = "generic"
NO_COMMAND = "-"
_GPG_FLAGS = "--pinentry-mode=error"


def _ask(label: str, value: str | None, interactive: bool, **kwargs: Any) -> Any:
    if value is not None:
        return value
    if not interactive:
        raise click.ClickException(f"--stdin needs the --{label} option")
    return click.prompt(label, **kwargs)


def _checked(
    label: str,
    value: str | None,
    interactive: bool,
    check: Callable[[str], str | None],
    **kwargs: Any,
) -> str:
    """Like `_ask` for a validated field: a prompt asks again, a flag or `--stdin` fails at once."""
    if value is not None:
        problem = check(value)
        if problem:
            raise click.ClickException(problem)
        return value
    if not interactive:
        raise click.ClickException(f"--stdin needs the --{label} option")

    def proc(answer: str) -> str:
        found = check(answer)
        if found:
            raise click.UsageError(found)
        return answer

    return str(click.prompt(label, value_proc=proc, **kwargs))


_WORD = re.compile(r"\"[^\"]*\"|'[^']*'|[^\s\"']+")


def split_command(text: str, *, posix: bool) -> list[str]:
    """Split a command line; non-POSIX keeps backslashes (Windows paths) and strips quote pairs.

    Raises ``ValueError`` on an unbalanced quote or a quote inside or against a word.
    """
    if posix:
        return shlex.split(text)
    out: list[str] = []
    pos = 0
    while True:
        while pos < len(text) and text[pos].isspace():
            pos += 1
        if pos == len(text):
            return out
        word = _WORD.match(text, pos)
        if word is None or (word.end() < len(text) and not text[word.end()].isspace()):
            raise ValueError(text[pos])
        token = word.group()
        out.append(token[1:-1] if token[0] in "\"'" else token)
        pos = word.end()


def _argv(text: str, *, name: str) -> list[str]:
    try:
        argv = split_command(text, posix=sys.platform != "win32")
    except ValueError:
        raise click.ClickException(f"the {name} command is not valid shell-style text") from None
    if not argv:
        raise click.ClickException(f"the {name} command is empty")
    found = argv[0] if Path(argv[0]).is_absolute() else shutil.which(argv[0])
    if found is None or not Path(found).is_absolute():
        raise click.ClickException(f"the {name} command was not found on PATH")
    return [found, *argv[1:]]


def _command(
    account_id: str, get: str | None, set_: str | None, interactive: bool
) -> dict[str, Any]:
    hint = interactive and is_wsl()
    default_get = f"pass show mailferret/{account_id}" if hint else None
    default_set = f"pass insert --multiline --force mailferret/{account_id}" if hint else None
    if hint:
        click.echo("A desktop keyring is rarely available on WSL; `pass` works (see the README).")
    if get is None and interactive:
        get = click.prompt("get command (prints the secret)", default=default_get)
    if get is None:
        raise click.ClickException("--stdin with --backend command needs --get-command")
    if set_ is None and interactive:
        set_ = click.prompt(
            f"set command (reads the secret from stdin; `{NO_COMMAND}` if you store it yourself)",
            default=default_set or NO_COMMAND,
        )
        if set_ == NO_COMMAND:
            set_ = None
    table: dict[str, Any] = {"get": _argv(get, name="get")}
    if set_:
        table["set"] = _argv(set_, name="set")
    if is_pass_recipe(table["get"]):
        table["env"] = {GPG_OPTS: _GPG_FLAGS}
    return table


def _account(
    config: Config,
    account_id: str,
    values: dict[str, Any],
    get: str | None,
    set_: str | None,
    interactive: bool,
) -> Account:
    try:
        presets = resolve_presets(config.presets)
    except ProviderError as exc:
        raise click.ClickException(str(exc)) from None
    choice = click.Choice([*sorted(presets), MANUAL])
    preset = values["preset"]
    if preset is None:
        preset = (
            click.prompt("preset", type=choice, default=DEFAULT_PRESET)
            if interactive
            else DEFAULT_PRESET
        )
    chosen = presets.get(preset)
    host, tls = values["host"], values["tls"]
    if host is None and (chosen is None or chosen.host is None):
        host = _ask("host", None, interactive)
    if tls is None and (chosen is None or chosen.tls is None):
        tls = _ask(
            "tls",
            None,
            interactive,
            type=click.Choice(["implicit", "starttls"]),
            default="implicit",
        )
    port = values["port"]
    if preset == MANUAL and port is None and interactive:
        default_port = DEFAULT_PORTS[tls]
        port = click.prompt("port", type=click.IntRange(1, 65535), default=default_port)
        port = None if port == default_port else port

    def login_check(login: str) -> str | None:
        return login_problem(preset, chosen, login) if chosen is not None else None

    login = _checked("login", values["login"], interactive, login_check)
    kind = _ask(
        "backend",
        values["backend"],
        interactive,
        type=click.Choice(["keyring", "command"]),
        default="command" if interactive and is_wsl() else "keyring",
    )
    fields: dict[str, Any] = {
        "preset": None if preset == MANUAL else preset,
        "host": host,
        "port": port,
        "tls": tls,
        "login": login,
        "credential_backend": kind,
    }
    if kind == "command":
        fields["credential_command"] = _command(account_id, get, set_, interactive)
    try:
        return Account.model_validate({k: v for k, v in fields.items() if v is not None})
    except ValidationError as exc:
        where = ", ".join(".".join(str(p) for p in e["loc"]) for e in exc.errors())
        raise click.ClickException(f"invalid account entry: {where}") from None


def _test(config: Config, data_dir: Path, factory: BackendFactory, account_id: str) -> None:
    try:
        runtime = build_runtime(config, data_dir=data_dir, backend_factory=factory)
    except BackendSelectionError as exc:
        raise backend_error(account_id, exc) from None
    try:
        runtime.resolve(account_id).session.call(lambda session: session.examine("INBOX"))
    except (AuthError, ConnectError, SessionError, CredentialError, ToolFailure) as exc:
        raise click.ClickException(
            f"connection test failed: {exc}. The account is saved; fix it and run "
            "`mailferret doctor`. The login is not retried."
        ) from None
    finally:
        runtime.close()


def _store(
    store: CredentialBackend,
    data_dir: Path,
    info: Resolved,
    limit: int,
    use_stdin: bool,
    command: bool,
) -> None:
    """The secret lives only in this frame (T-02, best effort)."""
    secret = read_stdin(limit) if use_stdin else prompt_secret(limit)
    store_secret(store, data_dir, info, secret, command)


@click.command()
@click.option("--stdin", "use_stdin", is_flag=True, help="Read the password from stdin.")
@click.option("--account", "account_id", help="Account id.")
@click.option(
    "--preset",
    help="Provider preset (default `generic`), or `none` to choose TLS mode and port.",
)
@click.option("--host", help="IMAP server host (manual entry).")
@click.option("--port", type=click.IntRange(1, 65535), help="Overrides the preset's port.")
@click.option(
    "--tls", type=click.Choice(["implicit", "starttls"]), help="Overrides the preset's TLS mode."
)
@click.option("--login", help="Login name, usually the mail address.")
@click.option("--backend", type=click.Choice(["keyring", "command"]))
@click.option("--get-command", help="With --backend command: prints the secret.")
@click.option("--set-command", help="With --backend command: stores the secret from stdin.")
@config_option
@click.pass_context
def setup(
    ctx: click.Context,
    /,
    use_stdin: bool,
    account_id: str | None,
    config_path: Path | None,
    get_command: str | None,
    set_command: str | None,
    **values: Any,
) -> None:
    """Add an account and test it read-only.

    Stores its password, then tests the connection.
    """
    check_channel(use_stdin)
    interactive = not use_stdin
    config = load_config(config_path)

    def account_check(value: str) -> str | None:
        if not re.fullmatch(ACCOUNT_ID_PATTERN, value):
            return f"an account id must {ACCOUNT_ID_RULE}"
        if value in config.accounts:
            return f"account {value} exists; use `mailferret auth set`"
        return None

    account_id = _checked("account", account_id, interactive, account_check, default="work")
    account = _account(config, account_id, values, get_command, set_command, interactive)
    new = config.model_copy(update={"accounts": {**config.accounts, account_id: account}})
    info = resolve(new, account_id)
    deps = deps_of(ctx)
    limits = new.limits.resolve()
    data_dir = deps.directory()
    store = make_backend(deps.backend_factory, account_id, info, data_dir, limits)
    command = account.credential_backend == "command"
    if command and (account.credential_command is None or account.credential_command.set is None):
        bind_existing(store, data_dir, info)
    else:
        _store(store, data_dir, info, limits.credential_command_output_bytes, use_stdin, command)
    try:
        write(new, config_path)
    except (OSError, ConfigError):
        unbind(data_dir, info, command, reason="cannot write the config file")
        raise click.ClickException("cannot write the config file") from None
    clear_markers(AuthMarkers(data_dir, pause_seconds=limits.auth_pause_seconds), info)
    click.echo(f"Saved account {account_id}; testing the connection (read-only).")
    _test(new, data_dir, deps.backend_factory, account_id)
    click.echo("The connection works: logged in and examined the INBOX.")
