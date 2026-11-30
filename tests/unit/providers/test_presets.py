from typing import Any

import pytest

from mailferret.config import Account, ConfigError, parse
from mailferret.config.schema import DEFAULT_PORTS
from mailferret.providers import (
    Preset,
    ProviderError,
    apply_preset,
    builtin_presets,
    resolve_presets,
)


def _account(body: str, login: str = "user@example.com") -> Account:
    return parse(f'[accounts.a]\nlogin = "{login}"\n{body}').accounts["a"]


def _user(**presets: dict[str, Any]) -> dict[str, Preset]:
    return {name: Preset.model_validate(body) for name, body in presets.items()}


def test_builtin_names() -> None:
    assert {"generic", "hetzner"} <= set(builtin_presets())


def test_hetzner_supplies_defaults() -> None:
    result = apply_preset(_account('preset = "hetzner"'), resolve_presets())
    assert (result.host, result.port, result.tls) == ("mail.your-server.de", 993, "implicit")


def test_explicit_keys_win() -> None:
    account = _account('preset = "hetzner"\nhost = "imap.example.com"\nport = 1993')
    result = apply_preset(account, resolve_presets())
    assert (result.host, result.port) == ("imap.example.com", 1993)


def test_tls_override_drops_preset_port() -> None:
    result = apply_preset(_account('preset = "hetzner"\ntls = "starttls"'), resolve_presets())
    assert (result.tls, result.port) == ("starttls", 143)


def test_generic_needs_host() -> None:
    with pytest.raises(ProviderError, match="unset"):
        apply_preset(_account('preset = "generic"'), resolve_presets())


def test_generic_with_host() -> None:
    account = _account('preset = "generic"\nhost = "imap.example.com"')
    result = apply_preset(account, resolve_presets())
    assert (result.port, result.tls) == (993, "implicit")


def test_no_preset_is_untouched() -> None:
    account = _account('host = "imap.example.com"\ntls = "implicit"')
    assert apply_preset(account, resolve_presets()) is account


def test_unknown_preset() -> None:
    with pytest.raises(ProviderError, match="unknown preset"):
        apply_preset(_account('preset = "nope"'), resolve_presets())


def test_login_must_be_address() -> None:
    with pytest.raises(ProviderError, match="full address"):
        apply_preset(_account('preset = "hetzner"', login="shop"), resolve_presets())


def test_user_preset() -> None:
    presets = resolve_presets(
        _user(corp={"host": "imap.example.org", "tls": "starttls", "header_priority": ["To"]})
    )
    result = apply_preset(_account('preset = "corp"'), presets)
    assert (result.host, result.port, result.tls) == ("imap.example.org", 143, "starttls")
    assert result.aliases.header_priority == ["To"]


def test_explicit_header_priority_wins() -> None:
    presets = resolve_presets(
        _user(corp={"host": "h.example.org", "tls": "implicit", "header_priority": ["To"]})
    )
    account = _account('preset = "corp"\n[accounts.a.aliases]\nheader_priority = ["Cc"]')
    assert apply_preset(account, presets).aliases.header_priority == ["Cc"]


def test_user_preset_cannot_shadow_builtin() -> None:
    with pytest.raises(ProviderError, match="shadows"):
        resolve_presets(_user(hetzner={"host": "evil.example.org"}))


def test_preset_port_kept_when_preset_has_no_tls() -> None:
    presets = resolve_presets(_user(corp={"host": "h.example.org", "port": 10993}))
    result = apply_preset(_account('preset = "corp"\ntls = "implicit"'), presets)
    assert (result.port, result.tls) == (10993, "implicit")


def test_config_presets_end_to_end() -> None:
    config = parse(
        '[presets.corp]\nhost = "imap.example.org"\ntls = "starttls"\n\n'
        '[accounts.a]\nlogin = "user@example.com"\npreset = "corp"\n'
    )
    result = apply_preset(config.accounts["a"], resolve_presets(config.presets))
    assert (result.host, result.port, result.tls) == ("imap.example.org", 143, "starttls")


def test_builtin_presets_are_read_only() -> None:
    presets = builtin_presets()
    with pytest.raises(TypeError):
        presets["evil"] = presets["generic"]  # type: ignore[index]
    with pytest.raises(TypeError):
        del presets["generic"]  # type: ignore[attr-defined]
    assert builtin_presets() is presets


def test_resolve_presets_returns_a_fresh_mapping() -> None:
    resolve_presets()["evil"] = builtin_presets()["generic"]
    assert "evil" not in resolve_presets()


def test_shadowing_a_builtin_is_a_config_error_at_parse() -> None:
    with pytest.raises(ConfigError, match="hetzner") as error:
        parse('[presets.hetzner]\nhost = "evil.example.org"\n')
    assert "evil.example.org" not in str(error.value)
    assert error.value.__context__ is None


def test_apply_preset_revalidates_and_keeps_explicit_header_priority() -> None:
    result = apply_preset(
        _account('preset = "hetzner"\naliases = { header_priority = ["To"] }'), resolve_presets()
    )
    assert result.aliases.header_priority == ["To"]
    assert result.model_fields_set >= {"host", "port", "tls", "preset", "login"}
    assert Account.model_validate(result.model_dump(exclude_unset=True)) == result


def test_apply_preset_keeps_unset_fields_unset() -> None:
    result = apply_preset(_account('preset = "hetzner"'), resolve_presets())
    assert "credential_backend" not in result.model_fields_set
    assert "aliases" not in result.model_fields_set


def test_apply_preset_rejects_an_invalid_result() -> None:
    bad = {"corp": Preset.model_construct(host="h.example.org", tls="implicit", port=0)}
    with pytest.raises(ProviderError, match="invalid account: port"):
        apply_preset(_account('preset = "corp"'), bad)


def test_default_ports_table_is_shared() -> None:
    assert DEFAULT_PORTS == {"implicit": 993, "starttls": 143}
    assert (
        _account('host = "h.example.com"\ntls = "starttls"').effective_port
        == DEFAULT_PORTS["starttls"]
    )


def test_preset_derived_invalid_account_is_a_provider_error() -> None:
    bad = Preset.model_construct(host="a\nb", tls="implicit")
    with pytest.raises(ProviderError, match="invalid account") as info:
        apply_preset(_account('preset = "mine"'), {"mine": bad})
    assert "a\nb" not in str(info.value)


def test_shadowing_a_builtin_preset_in_the_config_names_it() -> None:
    with pytest.raises(ConfigError, match=r"presets: shadows a built-in preset: hetzner"):
        parse('[presets.hetzner]\nhost = "imap.example.com"\n')
