"""The accounts a server instance serves: config in, one ``AccountSession`` per account out.

Connections open on a tool call, never at start-up, so a server with a broken account still
lists its tools and each call says what to fix (A§9.3).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from platformdirs import user_data_dir

from mailferret.aliases import AliasRules
from mailferret.auth import AuthMarkers, PasswordAuth, guard_connect
from mailferret.config import Account, Config
from mailferret.credentials import CommandBackend, CredentialBackend, EntryKey
from mailferret.credentials.keyring_backend import KeyringBackend
from mailferret.imap import AccountSession, ReadOnlySession, TlsMode, connect
from mailferret.imap.handle import ConnectHandle
from mailferret.limits import Limits
from mailferret.providers import ProviderError, apply_preset, resolve_presets
from mailferret.server.errors import NO_ACCOUNTS, ToolFailure

BackendFactory = Callable[[str, Account, Path, Limits], CredentialBackend]
_NEEDS_REPAIR: Final = "Account {account} is misconfigured; run `mailferret doctor`."


def default_data_dir() -> Path:
    return Path(user_data_dir("mailferret", appauthor=False, roaming=False))


def default_backend(
    account_id: str, account: Account, data_dir: Path, limits: Limits
) -> CredentialBackend:
    if account.credential_backend == "command" and account.credential_command is not None:
        command = account.credential_command
        return CommandBackend(data_dir, command.get, command.set, env=command.env, limits=limits)
    return KeyringBackend(data_dir, limits)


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
            raise ToolFailure("not_configured", _NEEDS_REPAIR.format(account=chosen))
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
    resolved = apply_preset(account, resolve_presets(config.presets))
    host, port, tls = resolved.host, resolved.effective_port, resolved.tls
    if host is None or port is None or tls is None:
        raise ProviderError("account leaves host, port or tls unset")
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
) -> Runtime:
    limits = config.limits.resolve()
    directory = data_dir or default_data_dir()
    accounts: dict[str, AccountRuntime] = {}
    broken: set[str] = set()
    for account_id, account in config.accounts.items():
        try:
            accounts[account_id] = _build(
                account_id, account, config, directory, limits, backend_factory
            )
        except (ProviderError, ValueError):
            broken.add(account_id)
    return Runtime(accounts, frozenset(broken), config.default_account, limits)
