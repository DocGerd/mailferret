"""Provider presets (A§2): defaults only, explicit account keys win."""

from __future__ import annotations

import tomllib
from collections.abc import Mapping
from functools import cache
from importlib import resources
from types import MappingProxyType
from typing import Any

from pydantic import ValidationError

from mailferret.config.schema import DEFAULT_PORTS, Account, Preset


class ProviderError(Exception):
    """Invalid preset or preset reference. Messages never contain field values."""


def _fields(error: ValidationError) -> str:
    return ", ".join(
        ".".join(str(part) for part in item["loc"]) or "<root>"
        for item in error.errors(include_input=False, include_url=False)
    )


def _parse(table: Mapping[str, Any]) -> dict[str, Preset]:
    presets: dict[str, Preset] = {}
    for name, body in table.items():
        try:
            presets[name] = Preset.model_validate(body)
        except ValidationError as error:
            message = f"built-in preset {name!r} is invalid: {_fields(error)}"
        else:
            continue
        # Raised outside the handler so __context__ holds no field values.
        raise ProviderError(message)
    return presets


@cache
def builtin_presets() -> Mapping[str, Preset]:
    text = resources.files(__package__).joinpath("presets.toml").read_text(encoding="utf-8")
    return MappingProxyType(_parse(tomllib.loads(text)))


def resolve_presets(user: Mapping[str, Preset] | None = None) -> dict[str, Preset]:
    """Built-in presets plus user presets; a user preset may not reuse a built-in name."""
    merged = dict(builtin_presets())
    for name, preset in (user or {}).items():
        if name in merged:
            raise ProviderError(f"user preset {name!r} shadows a built-in preset")
        merged[name] = preset
    return merged


def login_problem(name: str, preset: Preset, login: str) -> str | None:
    if preset.login_is_address and "@" not in login:
        return f"preset {name!r} needs the full address as login"
    return None


def apply_preset(account: Account, presets: Mapping[str, Preset]) -> Account:
    """Fill the account's unset host, port, tls and alias header priority from its preset."""
    if account.preset is None:
        return account
    preset = presets.get(account.preset)
    if preset is None:
        raise ProviderError(f"unknown preset {account.preset!r}")
    problem = login_problem(account.preset, preset, account.login)
    if problem:
        raise ProviderError(problem)

    tls = account.tls or preset.tls
    host = account.host or preset.host
    if host is None or tls is None:
        raise ProviderError(f"preset {account.preset!r} leaves host or tls unset")

    port = account.port
    if port is None:
        use_preset_port = preset.port is not None and preset.tls in (None, tls)
        port = preset.port if use_preset_port else DEFAULT_PORTS[tls]

    data = account.model_dump(exclude_unset=True)
    data.update(host=host, port=port, tls=tls)
    if preset.header_priority is not None and "header_priority" not in (
        account.aliases.model_fields_set
    ):
        data["aliases"] = {
            **data.get("aliases", {}),
            "header_priority": list(preset.header_priority),
        }
    try:
        return Account.model_validate(data)
    except ValidationError as error:
        message = f"preset {account.preset!r} yields an invalid account: {_fields(error)}"
    raise ProviderError(message)
