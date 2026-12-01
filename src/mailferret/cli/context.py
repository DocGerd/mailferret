"""Shared CLI plumbing: config loading, account resolution and the injectable dependencies."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import click

from mailferret.config import (
    Account,
    Config,
    ConfigError,
    default_data_dir,
    load,
    resolve_location,
)
from mailferret.credentials import CredentialBackend, CredentialError, EntryKey
from mailferret.credentials.registry import BackendSelectionError
from mailferret.limits import Limits
from mailferret.providers import BackendFactory, ProviderError, default_backend, resolve_account
from mailferret.registration.runtime import plain


def config_option(function: Callable[..., Any]) -> Callable[..., Any]:
    return click.option(
        "--config",
        "config_path",
        type=click.Path(dir_okay=False, path_type=Path),
        help="Config file; overrides MAILFERRET_CONFIG.",
    )(function)


@dataclass
class Deps:
    """Where tests substitute the data directory and the credential backend."""

    data_dir: Path | None = None
    backend_factory: BackendFactory = field(default=default_backend)

    def directory(self) -> Path:
        return self.data_dir or default_data_dir()


def deps_of(ctx: click.Context) -> Deps:
    obj = ctx.find_object(Deps)
    return obj if obj is not None else Deps()


def require_existing_config(
    config_path: Path | None, env: Mapping[str, str] | None = None, *, flag: bool = True
) -> None:
    """``flag=False`` is for commands without ``--config``: only the environment is checked."""
    location = resolve_location(config_path, env)
    if location.overridden and not location.path.exists():
        source = "--config or MAILFERRET_CONFIG" if flag else "MAILFERRET_CONFIG"
        raise click.ClickException(
            f"config file {plain(str(location.path))} does not exist; it was set by {source}. "
            "`mailferret setup` creates it."
        )


def load_config(config_path: Path | None, *, must_exist: bool = False) -> Config:
    if must_exist:
        require_existing_config(config_path)
    try:
        return load(config_path)
    except ConfigError as exc:
        raise click.ClickException(str(exc)) from None


@dataclass(frozen=True)
class Resolved:
    account_id: str
    account: Account
    key: EntryKey
    host: str


def resolve(config: Config, account_id: str) -> Resolved:
    account = config.accounts.get(account_id)
    if account is None:
        known = ", ".join(sorted(config.accounts)) or "none"
        raise click.ClickException(f"no such account; configured: {known}")
    try:
        found = resolve_account(account, config.presets)
        key = EntryKey(account_id, found.account.login, found.host)
    except (ProviderError, CredentialError) as exc:
        raise click.ClickException(f"account {account_id} is unusable: {exc}") from None
    return Resolved(account_id, found.account, key, found.host)


def backend_error(account_id: str, exc: BackendSelectionError) -> click.ClickException:
    return click.ClickException(f"account {account_id}: credential backend: {exc}")


def make_backend(
    factory: BackendFactory, account_id: str, resolved: Resolved, data_dir: Path, limits: Limits
) -> CredentialBackend:
    try:
        return factory(account_id, resolved.account, data_dir, limits)
    except BackendSelectionError as exc:
        raise backend_error(account_id, exc) from None
