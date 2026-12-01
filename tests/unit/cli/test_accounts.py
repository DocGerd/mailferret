from __future__ import annotations

from pathlib import Path

import pytest

from mailferret.auth import AuthMarkers
from mailferret.cli import main
from mailferret.cli.context import Deps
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


def test_an_explicit_missing_config_is_an_error_naming_the_path(env: Env) -> None:
    env.config.unlink()
    result = env.run("accounts", "list")
    assert result.exit_code != 0
    assert str(env.config) in result.output
    assert "--config or MAILFERRET_CONFIG" in result.output
    assert "mailferret setup" in result.output


def test_a_missing_config_from_the_environment_is_an_error(
    env: Env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    missing = tmp_path / "from-env.toml"
    monkeypatch.setenv("MAILFERRET_CONFIG", str(missing))
    result = env.runner.invoke(main, ["accounts", "list"], obj=Deps(env.data_dir))
    assert result.exit_code != 0
    assert str(missing) in result.output


def test_a_missing_default_config_stays_friendly(env: Env) -> None:
    result = env.runner.invoke(main, ["accounts", "list"], obj=Deps(env.data_dir))
    assert result.exit_code == 0
    assert "No accounts configured" in result.output


def test_a_control_character_in_the_config_path_is_not_echoed(env: Env, tmp_path: Path) -> None:
    hostile = str(tmp_path / "x\x1b]0;pwned\x07y.toml")
    for args in (["--config", hostile], []):
        result = env.runner.invoke(
            main,
            ["accounts", "list", *args],
            obj=Deps(env.data_dir),
            env={"MAILFERRET_CONFIG": hostile} if not args else None,
        )
        assert result.exit_code != 0
        assert "\x1b" not in result.output and "\x07" not in result.output
        assert "x?]0;pwned?y.toml" in result.output
