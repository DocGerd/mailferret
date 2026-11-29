"""Shared CLI plumbing: config loading, account resolution and the injectable dependencies."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import click

from mailferret.config import Account, Config, ConfigError, load
from mailferret.credentials import CredentialError, EntryKey
from mailferret.providers import ProviderError, apply_preset, resolve_presets
from mailferret.server.runtime import BackendFactory, default_backend, default_data_dir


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


def load_config(config_path: Path | None) -> Config:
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
        resolved = apply_preset(account, resolve_presets(config.presets))
        if resolved.host is None:
            raise ProviderError("account leaves host unset")
        key = EntryKey(account_id, resolved.login, resolved.host)
    except (ProviderError, CredentialError) as exc:
        raise click.ClickException(f"account {account_id} is unusable: {exc}") from None
    return Resolved(account_id, resolved, key, resolved.host)
