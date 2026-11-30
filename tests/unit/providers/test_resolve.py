from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from mailferret.config import Account, parse
from mailferret.credentials import CommandBackend
from mailferret.credentials.keyring_backend import KeyringBackend
from mailferret.limits import Limits
from mailferret.providers import ProviderError, default_backend, resolve_account


def _account(body: str, login: str = "user@example.com") -> Account:
    return parse(f'[accounts.a]\nlogin = "{login}"\n{body}').accounts["a"]


def test_resolves_a_preset_account() -> None:
    found = resolve_account(_account('preset = "hetzner"'))
    assert (found.host, found.port, found.tls) == ("mail.your-server.de", 993, "implicit")
    assert found.account.host == found.host


def test_user_presets_are_used() -> None:
    config = parse(
        '[presets.corp]\nhost = "imap.example.org"\ntls = "starttls"\n\n'
        '[accounts.a]\nlogin = "user@example.com"\npreset = "corp"\n'
    )
    found = resolve_account(config.accounts["a"], config.presets)
    assert (found.host, found.port, found.tls) == ("imap.example.org", 143, "starttls")


def test_explicit_account_needs_no_preset() -> None:
    found = resolve_account(_account('host = "imap.example.com"\ntls = "starttls"'))
    assert (found.host, found.port, found.tls) == ("imap.example.com", 143, "starttls")


def test_unset_host_raises() -> None:
    with pytest.raises(ProviderError, match="unset"):
        resolve_account(_account('preset = "generic"'))


def test_unset_port_or_tls_raises() -> None:
    bare = Account.model_construct(login="user@example.com", host="imap.example.com", tls=None)
    with pytest.raises(ProviderError, match="unset"):
        resolve_account(bare)
    no_port = Account.model_construct(login="user@example.com", host="h.example.com", tls="x")
    with pytest.raises(ProviderError, match="unset"):
        resolve_account(no_port)


def test_default_backend_maps_account_fields(tmp_path: Path) -> None:
    assert isinstance(
        default_backend(
            "a", _account('host = "h.example.com"\ntls = "implicit"'), tmp_path, Limits()
        ),
        KeyringBackend,
    )
    command = _account(
        'host = "h.example.com"\ntls = "implicit"\ncredential_backend = "command"\n'
        'credential_command = { get = ["/bin/get"] }'
    )
    assert isinstance(default_backend("a", command, tmp_path, Limits()), CommandBackend)


@pytest.mark.parametrize("module", ["mailferret.providers", "mailferret.config"])
def test_imports_in_a_fresh_interpreter(module: str) -> None:
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-I", "-c", f"import {module}"], check=False, capture_output=True
    )
    assert result.returncode == 0, result.stderr
