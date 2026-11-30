"""Account resolution and backend wiring shared by the server and the CLI."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from mailferret.config.schema import Account, Preset
from mailferret.credentials.protocol import CredentialBackend
from mailferret.credentials.registry import select_backend
from mailferret.limits import Limits
from mailferret.providers.presets import ProviderError, apply_preset, resolve_presets

BackendFactory = Callable[[str, Account, Path, Limits], CredentialBackend]


@dataclass(frozen=True, slots=True)
class ResolvedAccount:
    account: Account
    host: str
    port: int
    tls: Literal["implicit", "starttls"]


def resolve_account(
    account: Account, user_presets: Mapping[str, Preset] | None = None
) -> ResolvedAccount:
    resolved = apply_preset(account, resolve_presets(user_presets))
    host, port, tls = resolved.host, resolved.effective_port, resolved.tls
    if host is None or port is None or tls is None:
        raise ProviderError("host, port or tls is unset")
    return ResolvedAccount(resolved, host, port, tls)


def default_backend(
    account_id: str, account: Account, data_dir: Path, limits: Limits
) -> CredentialBackend:
    command = account.credential_command
    return select_backend(
        account.credential_backend,
        data_dir,
        limits,
        get=command.get if command else None,
        set_=command.set if command else None,
        env=command.env if command else None,
    )
