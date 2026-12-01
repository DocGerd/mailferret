from __future__ import annotations

from mailferret.auth import AuthMarkers
from mailferret.credentials import EntryKey
from tests.unit.cli.conftest import CONFIG, HOST, LOGIN, Env


def test_lists_accounts_without_a_secret(env: Env) -> None:
    result = env.run("accounts", "list")
    assert result.exit_code == 0
    assert f"work  {LOGIN} ({HOST})  keyring  ok" in result.output
    assert f"{LOGIN}@" not in result.output
    assert env.backend._store == {}


def test_a_rejection_shows_as_auth_failed(env: Env) -> None:
    AuthMarkers(env.data_dir).record_rejected(EntryKey("work", LOGIN, HOST))
    assert "auth_failed" in env.run("accounts", "list").output


def test_no_accounts_names_setup(env: Env) -> None:
    env.config.write_text("schema_version = 1\n", encoding="utf-8")
    result = env.run("accounts", "list")
    assert result.exit_code == 0
    assert "mailferret setup" in result.output


def test_an_unusable_account_is_listed(env: Env) -> None:
    env.config.write_text(
        CONFIG + '\n[accounts.broken]\npreset = "nope"\nlogin = "u@example.com"\n',
        encoding="utf-8",
    )
    output = env.run("accounts", "list").output
    assert "broken  unusable" in output
    assert "work" in output


def test_an_invalid_config_is_an_error_without_values(env: Env) -> None:
    env.config.write_text(
        "[accounts.work]\npassword = 'canary-value'  # pii-check: ignore\n", encoding="utf-8"
    )
    result = env.run("accounts", "list")
    assert result.exit_code != 0
    assert "canary-value" not in result.output
