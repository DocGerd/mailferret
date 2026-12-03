"""Per-account checks of ``doctor``: backend, credential lookup, connectivity, TLS.

No login is sent (T-16): the connection test stops at the verified, unauthenticated session.
The looked-up secret is dropped at once and never printed (T-02, T-03).
"""

from __future__ import annotations

import os
import shlex
import threading
from pathlib import Path
from typing import Final

from mailferret.auth import AuthMarkers
from mailferret.cli.doctor_report import Report, printable
from mailferret.config import Account, Config
from mailferret.credentials import (
    BackendDescription,
    CredentialBackend,
    CredentialBackendUnavailable,
    CredentialError,
    CredentialLimitExceeded,
    CredentialLocked,
    CredentialNotFound,
    CredentialTimeout,
    EntryKey,
)
from mailferret.credentials.errors import Cause
from mailferret.credentials.recipe import GPG_OPTS, gpg_opts_allowed, is_pass_recipe
from mailferret.credentials.registry import BackendSelectionError, read_only
from mailferret.imap import ConnectError, ConnectHandle, ReadOnlySession, TlsMode, connect
from mailferret.limits import Limits
from mailferret.providers import BackendFactory, ProviderError, resolve_account

_BUS_EXAMPLE: Final = "export DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/$(id -u)/bus"
_BUS_NEEDS: Final = "(needs a running session bus and a Secret Service provider)"
_KEYRING_PREFIX: Final = "the system keyring is not usable"

_BUS_HINTS: Final = {
    "unset": "DBUS_SESSION_BUS_ADDRESS is unset; export it",
    "refused": "DBUS_SESSION_BUS_ADDRESS has no usable `unix:` entry; set it to one",
    "missing_path": (
        "the socket named in DBUS_SESSION_BUS_ADDRESS does not exist; "
        "start the session bus or correct the address"
    ),
}

_NO_BACKEND_REASONS: Final = frozenset({"fail", "null", "plaintext", "chainer_empty"})

_NO_BACKEND: Final = (
    f"{Cause.NO_KEYRING.value}; install and start a Secret Service provider "
    "such as GNOME Keyring or KeePassXC"
)

_STATUS_HINTS: Final = {
    "unavailable": _NO_BACKEND,
    "error": "the keyring probe failed",
    "locked": "the keyring is locked; unlock it",
    "timeout": "the keyring probe timed out",
}

_NO_LOOKUP: Final = frozenset({"unavailable", "error", "locked", "timeout"})

_CONNECT_HINTS: Final = {
    "tls_verify_failed": (
        "the certificate was not accepted; for a private CA set `ca_file` on the account "
        "(verification cannot be turned off)"
    ),
    "tls_failed": "check that `tls` matches the port (implicit TLS is usually 993, STARTTLS 143)",
    "starttls_unavailable": 'the server does not offer STARTTLS; try `tls = "implicit"`',
    "connect_failed": "check `host`, `port` and the network",
    "timeout": "check `host`, `port` and the network",
    "ca_file_unreadable": "check that `ca_file` is a readable PEM file",
}


def _with_cause(text: str, exc: CredentialError) -> str:
    return f"{text}: {exc.cause_text}" if exc.cause_text else text


def _lookup_failure(exc: CredentialError, account_id: str) -> str:
    if isinstance(exc, CredentialNotFound):
        return f"no secret stored; run `mailferret auth set {account_id}`"
    if isinstance(exc, CredentialLocked):
        return "the credential store is locked; unlock it (for `pass`, decrypt any entry once)"
    if isinstance(exc, CredentialTimeout):
        return "the lookup timed out (it is bounded and was killed)"
    if isinstance(exc, CredentialBackendUnavailable):
        return _with_cause("the backend is unavailable", exc)
    if isinstance(exc, CredentialLimitExceeded):
        return "the backend printed more than the secret limit allows"
    return _with_cause("the lookup failed", exc)


def _check_command(report: Report, name: str, account: Account) -> None:
    command = account.credential_command
    if command is None:
        return
    for kind, argv in (("get", command.get), ("set", command.set)):
        if argv is None:
            continue
        report.info(f"{name}: credential command {kind}: {printable(shlex.join(argv))}")
        exe = Path(argv[0])
        if not exe.is_absolute():
            report.fail(f"{name}: the {kind} command's executable is not an absolute path")
        elif not exe.is_file() or not os.access(exe, os.X_OK):
            report.fail(f"{name}: the {kind} command's executable is missing or not executable")
    if not gpg_opts_allowed(command.env.get(GPG_OPTS, "")):
        report.fail(
            f"{name}: {GPG_OPTS} holds a token outside the allowlist "
            "(--pinentry-mode=error, --quiet, --no-tty); the backend refuses it"
        )
    if command.env:
        report.info(
            f"{name}: credential command env names: {printable(', '.join(sorted(command.env)))}"
        )
    if is_pass_recipe(command.get):
        report.ok(f"{name}: the `pass` recipe applies (locked store detected, no pinentry)")
    else:
        report.info(f"{name}: no `pass` recipe: a locked store cannot be told from other errors")


def _keyring_failure(description: BackendDescription) -> str:
    if description.bus in _BUS_HINTS:
        return f"{_BUS_HINTS[description.bus]}, for example `{_BUS_EXAMPLE}` {_BUS_NEEDS}"
    if description.reason == "unlisted":
        return Cause.KEYRING_UNLISTED.value
    if description.reason in _NO_BACKEND_REASONS:
        return _NO_BACKEND
    hint = _STATUS_HINTS.get(description.status)
    return hint or f"the probe reported {description.status}"


def _describe(report: Report, name: str, backend: CredentialBackend) -> BackendDescription | None:
    try:
        description = backend.describe()
    except CredentialError as exc:
        report.fail(_with_cause(f"{name}: the credential backend could not be inspected", exc))
        return None
    if description.kind == "keyring" and description.status != "ok":
        line = f"{name}: {_KEYRING_PREFIX}: {_keyring_failure(description)}"
        if description.wsl:
            line += (
                "; a desktop keyring is rarely available on WSL, so use a `pass` command "
                "backend (`mailferret setup`, see the README)"
            )
        report.fail(line)
        return description
    chosen = description.backend or "not reported"
    secure = "secure" if description.secure else "not confirmed secure"
    line = (
        f"{name}: credential backend {description.kind} ({chosen}), {secure}, {description.status}"
    )
    if description.kind == "keyring" and not description.secure:
        report.warn(line)
    else:
        report.ok(line)
    return description


def _lookup(
    report: Report, name: str, backend: CredentialBackend, key: EntryKey, account_id: str
) -> None:
    try:
        backend.get(key)
    except CredentialError as exc:
        report.fail(f"{name}: {_lookup_failure(exc, account_id)}")
    else:
        report.ok(f"{name}: a secret is stored (value not shown)")


def _bounded_connect(
    host: str, port: int, mode: TlsMode, limits: Limits, ca_file: Path | None
) -> ReadOnlySession:
    """``connect`` under the L-13 deadline: DNS and the TCP connect are not otherwise bounded."""
    handle = ConnectHandle()
    done = threading.Event()
    abandoned = threading.Event()
    outcome: list[ReadOnlySession | ConnectError] = []

    def work() -> None:
        try:
            session = connect(host, port, mode, limits=limits, ca_file=ca_file, handle=handle)
        except ConnectError as exc:
            outcome.append(exc)
        else:
            outcome.append(session)
            if abandoned.is_set():
                session.close()
        finally:
            done.set()

    threading.Thread(target=work, daemon=True).start()
    if not done.wait(limits.tool_deadline_seconds):
        abandoned.set()
        handle.shutdown()
        raise ConnectError("timeout")
    result = outcome[0]
    if isinstance(result, ConnectError):
        raise result
    return result


def _connect(
    report: Report, name: str, host: str, port: int, tls: str, limits: Limits, ca_file: Path | None
) -> None:
    mode = TlsMode.IMPLICIT if tls == "implicit" else TlsMode.STARTTLS
    try:
        session = _bounded_connect(host, port, mode, limits, ca_file)
    except ConnectError as exc:
        hint = _CONNECT_HINTS.get(exc.code)
        report.fail(f"{name}: cannot connect ({exc.code}): {exc}" + (f"; {hint}" if hint else ""))
        return
    session.close()
    report.ok(f"{name}: connected to {host}:{port} with {tls} TLS and a verified certificate")


def check_account(
    report: Report,
    config: Config,
    account_id: str,
    limits: Limits,
    data_dir: Path,
    factory: BackendFactory,
    *,
    connect_allowed: bool,
) -> None:
    name = f"account {account_id}"
    try:
        found = resolve_account(config.accounts[account_id], config.presets)
    except ProviderError as exc:
        report.fail(f"{name}: {exc}")
        return
    account, host, port, tls = found.account, found.host, found.port, found.tls
    ca_file = Path(account.ca_file).expanduser() if account.ca_file else None
    report.info(
        f"{name}: {host}:{port}, tls {tls}" + (f", ca_file {printable(ca_file)}" if ca_file else "")
    )
    if ca_file is not None and not os.access(ca_file, os.R_OK):
        report.fail(f"{name}: ca_file is not readable: {printable(ca_file)}")
    try:
        key = EntryKey(account_id, account.login, host)
    except CredentialError:
        report.fail(f"{name}: the host or login is not usable as a credential key")
        return
    _check_command(report, name, account)
    try:
        backend = read_only(factory(account_id, account, data_dir, limits))
    except BackendSelectionError as exc:
        report.fail(f"{name}: credential backend: {printable(exc)}")
        return
    description = _describe(report, name, backend)
    if description is not None and description.status not in _NO_LOOKUP:
        _lookup(report, name, backend, key, account_id)
    marker = AuthMarkers(data_dir, pause_seconds=limits.auth_pause_seconds).blocked(key)
    if marker == "rejected":
        report.fail(
            f"{name}: the server rejected the login; fix the secret, then "
            f"`mailferret auth retry {account_id}`"
        )
    elif marker is not None:
        report.warn(f"{name}: a login attempt is unresolved; logins are paused for a while")
    if connect_allowed:
        _connect(report, name, host, port, tls, limits, ca_file)
    else:
        report.info(f"{name}: connection test skipped: the imaplib hooks failed their check")
