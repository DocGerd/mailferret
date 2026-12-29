"""The accounts a server instance serves: config in, one ``AccountSession`` per account out.

Connections open on a tool call, never at start-up, so a server with a broken account still
lists its tools and each call says what to fix (A§9.3).
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, cast

from mailferret.aliases import AliasRules
from mailferret.auth import AuthMarkers, PasswordAuth, guard_connect
from mailferret.config import Account, Config, default_data_dir
from mailferret.credentials import CredentialBackend, CredentialRejected, EntryKey
from mailferret.imap import (
    AccountSession,
    ConnectHandle,
    GuardedSession,
    ReadOnlySession,
    TlsMode,
    connect,
)
from mailferret.limits import Limits
from mailferret.logging import event, get_logger
from mailferret.providers import BackendFactory, ProviderError, default_backend, resolve_account
from mailferret.server.errors import NO_ACCOUNTS, ToolFailure, broken_account

_LOG = get_logger("server")


class ScopedConnect[Scope, S: GuardedSession](Protocol):
    """A connect for one limited use: ``scope`` is what the session may do."""

    def __call__(
        self,
        host: str,
        port: int,
        mode: TlsMode,
        *,
        scope: Scope,
        deadline: float,
        started: float,
        limits: Limits,
        ca_file: Path | None = None,
        handle: ConnectHandle | None = None,
    ) -> S: ...


@dataclass(frozen=True, slots=True)
class _Binding:
    """What the read session and every other connection of an account share (T-16)."""

    host: str
    port: int
    mode: TlsMode
    ca_file: Path | None
    limits: Limits
    auth: PasswordAuth
    key: EntryKey
    backend: CredentialBackend

    def guard(
        self, open_session: Callable[[ConnectHandle], GuardedSession]
    ) -> Callable[[ConnectHandle], GuardedSession]:
        # `guard_connect` is typed for the read session and looks at none of it.
        return guard_connect(
            self.auth, self.key, cast("Callable[[ConnectHandle], ReadOnlySession]", open_session)
        )

    def log_in(self, session: GuardedSession) -> None:
        self.auth.authenticate(session, self.key, self.backend)


class AccountConnector[Scope, S: GuardedSession]:
    """``open_with`` bound to one account: its server, TLS, login marker and login."""

    def __init__(self, binding: _Binding, open_with: ScopedConnect[Scope, S]) -> None:
        self._binding = binding
        self._open = open_with

    def connect(self, scope: Scope, handle: ConnectHandle, *, deadline: float, started: float) -> S:
        bound = self._binding

        def open_session(handle: ConnectHandle) -> S:
            return self._open(
                bound.host,
                bound.port,
                bound.mode,
                scope=scope,
                deadline=deadline,
                started=started,
                limits=bound.limits,
                ca_file=bound.ca_file,
                handle=handle,
            )

        return cast("S", bound.guard(open_session)(handle))

    def log_in(self, session: S) -> None:
        self._binding.log_in(session)


@dataclass(frozen=True, slots=True)
class AccountRuntime:
    id: str
    host: str
    port: int
    tls: str
    rules: AliasRules
    limits: Limits
    session: AccountSession
    binding: _Binding

    def connector[Scope, S: GuardedSession](
        self, open_with: ScopedConnect[Scope, S]
    ) -> AccountConnector[Scope, S]:
        return AccountConnector(self.binding, open_with)


class Runtime:
    def __init__(
        self,
        accounts: Mapping[str, AccountRuntime],
        broken: frozenset[str],
        default_account: str | None,
        limits: Limits,
        data_dir: Path | None = None,
    ) -> None:
        self.data_dir = data_dir
        self.accounts = dict(accounts)
        self.broken = broken
        self.default_account = default_account
        self.limits = limits

    def ids(self) -> list[str]:
        return sorted({*self.accounts, *self.broken})

    def resolve(self, account: str | None) -> AccountRuntime:
        """The account a call is for; ``account`` is required unless there is exactly one
        account or a default (T-14)."""
        ids = self.ids()
        if not ids:
            raise ToolFailure("not_configured", NO_ACCOUNTS)
        chosen = account
        if chosen is None:
            if self.default_account is not None:
                chosen = self.default_account
            elif len(ids) == 1:
                chosen = ids[0]
            else:
                raise ToolFailure("invalid_input", "account is required: " + ", ".join(ids))
        if chosen in self.broken:
            raise ToolFailure("not_configured", broken_account(chosen))
        found = self.accounts.get(chosen)
        if found is None:
            raise ToolFailure("not_found", "no such account; configured: " + ", ".join(ids))
        return found

    def close(self) -> None:
        for account in self.accounts.values():
            account.session.close()


def _build(
    account_id: str,
    account: Account,
    config: Config,
    data_dir: Path,
    limits: Limits,
    backend_factory: BackendFactory,
) -> AccountRuntime:
    found = resolve_account(account, config.presets)
    resolved, host, port, tls = found.account, found.host, found.port, found.tls
    key = EntryKey(account_id, resolved.login, host)
    backend = backend_factory(account_id, resolved, data_dir, limits)
    auth = PasswordAuth(AuthMarkers(data_dir, pause_seconds=limits.auth_pause_seconds))
    ca_file = Path(resolved.ca_file).expanduser() if resolved.ca_file else None
    mode = TlsMode.IMPLICIT if tls == "implicit" else TlsMode.STARTTLS

    binding = _Binding(host, port, mode, ca_file, limits, auth, key, backend)

    def open_session(handle: ConnectHandle) -> ReadOnlySession:
        return connect(host, port, mode, limits=limits, ca_file=ca_file, handle=handle)

    session = AccountSession(guard_connect(auth, key, open_session), binding.log_in, limits)
    rules = AliasRules.from_config(resolved.aliases)
    return AccountRuntime(account_id, host, port, tls, rules, limits, session, binding)


def build_runtime(
    config: Config,
    *,
    data_dir: Path | None = None,
    backend_factory: BackendFactory = default_backend,
    limits: Limits | None = None,
) -> Runtime:
    limits = limits if limits is not None else config.limits.resolve()
    directory = data_dir or default_data_dir()
    accounts: dict[str, AccountRuntime] = {}
    broken: set[str] = set()
    for account_id, account in config.accounts.items():
        try:
            accounts[account_id] = _build(
                account_id, account, config, directory, limits, backend_factory
            )
        except (ProviderError, ValueError, CredentialRejected):
            broken.add(account_id)
    return Runtime(accounts, frozenset(broken), config.default_account, limits, directory)


class RuntimeHolder:
    """The runtime in use. While it has no account, ``refresh`` may replace it once; a runtime
    with accounts is never swapped (in-flight calls, per-account locks)."""

    def __init__(
        self, runtime: Runtime, reload: Callable[[], Runtime | None] | None = None
    ) -> None:
        self._current = runtime
        self._reload = reload
        self._lock = threading.Lock()
        self._builds_lock = threading.Lock()
        self._builds: dict[str | None, ThreadPoolExecutor] = {}
        self._builds_closed = False

    def build_pool(self, key: str | None = None) -> ThreadPoolExecutor:
        """The single-slot executor for result builds of ``key`` (an account id, or ``None`` for
        calls without one), apart from the default one the IMAP workers use. An overrun build
        holds only its own slot until its thread ends: later builds of that key queue behind it
        inside their own timeout scope, other keys are unaffected."""
        with self._builds_lock:
            if self._builds_closed:
                raise RuntimeError("the build pool is shut down")
            pool = self._builds.get(key)
            if pool is None:
                pool = self._builds[key] = ThreadPoolExecutor(
                    max_workers=1, thread_name_prefix="mailferret-build"
                )
            return pool

    def shutdown_builds(self) -> None:
        """Drop queued builds without waiting for a running one."""
        with self._builds_lock:
            self._builds_closed = True
            pools, self._builds = list(self._builds.values()), {}
        for pool in pools:
            pool.shutdown(wait=False, cancel_futures=True)

    @property
    def current(self) -> Runtime:
        return self._current

    def refresh(self) -> Runtime:
        """Blocking. A failing ``reload`` raises and leaves the runtime as it was, as does one
        whose accounts are all unusable: that raises ``not_configured`` naming them, and the
        next call reads the file again."""
        if self._current.ids() or self._reload is None:
            return self._current
        with self._lock:
            if not self._current.ids():
                found = self._reload()
                if found is not None and found.accounts:
                    self._current = found
                elif found is not None and found.ids():
                    failure = ToolFailure(
                        "not_configured", " ".join(broken_account(i) for i in found.ids())
                    )
                    event(_LOG, logging.WARNING, "reload_unusable", count=len(found.ids()))
                    raise failure
            return self._current
