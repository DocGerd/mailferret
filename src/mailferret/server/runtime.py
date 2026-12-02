"""The accounts a server instance serves: config in, one ``AccountSession`` per account out.

Connections open on a tool call, never at start-up, so a server with a broken account still
lists its tools and each call says what to fix (A§9.3).
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from mailferret.aliases import AliasRules
from mailferret.auth import AuthMarkers, PasswordAuth, guard_connect
from mailferret.config import Account, Config, default_data_dir
from mailferret.credentials import CredentialRejected, EntryKey
from mailferret.imap import AccountSession, ConnectHandle, ReadOnlySession, TlsMode, connect
from mailferret.limits import Limits
from mailferret.providers import BackendFactory, ProviderError, default_backend, resolve_account
from mailferret.server.errors import NO_ACCOUNTS, ToolFailure, broken_account


@dataclass(frozen=True, slots=True)
class AccountRuntime:
    id: str
    host: str
    port: int
    tls: str
    rules: AliasRules
    limits: Limits
    session: AccountSession


class Runtime:
    def __init__(
        self,
        accounts: Mapping[str, AccountRuntime],
        broken: frozenset[str],
        default_account: str | None,
        limits: Limits,
    ) -> None:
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

    def open_session(handle: ConnectHandle) -> ReadOnlySession:
        return connect(host, port, mode, limits=limits, ca_file=ca_file, handle=handle)

    def log_in(session: ReadOnlySession) -> None:
        auth.authenticate(session, key, backend)

    session = AccountSession(guard_connect(auth, key, open_session), log_in, limits)
    return AccountRuntime(
        account_id, host, port, tls, AliasRules.from_config(resolved.aliases), limits, session
    )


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
    return Runtime(accounts, frozenset(broken), config.default_account, limits)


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
        self._builds: ThreadPoolExecutor | None = None
        self._builds_closed = False

    def build_pool(self) -> ThreadPoolExecutor:
        """The executor for result builds, apart from the default one the IMAP workers use: one
        thread per account, so an overrun build costs a slot, never an IMAP worker."""
        with self._builds_lock:
            if self._builds is None:
                if self._builds_closed:
                    raise RuntimeError("the build pool is shut down")
                self._builds = ThreadPoolExecutor(
                    max_workers=max(1, len(self._current.ids())),
                    thread_name_prefix="mailferret-build",
                )
            return self._builds

    def shutdown_builds(self) -> None:
        """Drop queued builds without waiting for a running one."""
        with self._builds_lock:
            self._builds_closed = True
            pool, self._builds = self._builds, None
        if pool is not None:
            pool.shutdown(wait=False, cancel_futures=True)

    @property
    def current(self) -> Runtime:
        return self._current

    def refresh(self) -> Runtime:
        """Blocking. A failing ``reload`` raises and leaves the runtime as it was."""
        if self._current.ids() or self._reload is None:
            return self._current
        with self._lock:
            if not self._current.ids():
                found = self._reload()
                if found is not None and found.ids():
                    self._current = found
            return self._current
