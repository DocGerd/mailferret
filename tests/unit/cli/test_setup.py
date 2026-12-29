"""`setup` (T-01, T-02, T-10, T-20, R5): same gate as `auth set`, a read-only connection test."""

from __future__ import annotations

import importlib
import os
import sys
import tomllib
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from mailferret.auth import AuthMarkers
from mailferret.config import parse
from mailferret.credentials import CredentialBackendError, EntryKey, Secret
from mailferret.credentials.bindings import check_binding
from tests.support.imap_fake import FakeImapServer, TlsMaterial
from tests.unit.cli.conftest import LOGIN, PASSWORD, Env, auth_cli
from tests.unit.cli.test_serve import BREAKS

setup_cli = importlib.import_module("mailferret.cli.setup")
KEY = EntryKey("work", LOGIN, "127.0.0.1")
Tty = Callable[[bool], None]
CAPS = ["IMAP4rev1", "AUTH=PLAIN"]


@pytest.fixture
def server(
    tls_material: TlsMaterial, monkeypatch: pytest.MonkeyPatch, env: Env
) -> Iterator[FakeImapServer]:
    env.config.write_text("schema_version = 1\n", encoding="utf-8")
    monkeypatch.setenv("SSL_CERT_FILE", str(tls_material.cert_file))
    with FakeImapServer(tls=tls_material, implicit_tls=True, capabilities=CAPS) as srv:
        yield srv


def _manual(server: FakeImapServer, *extra: str, backend: str = "keyring") -> list[str]:
    return [
        "setup",
        "--account",
        "work",
        "--preset",
        "none",
        "--host",
        "127.0.0.1",
        "--port",
        str(server.port),
        "--tls",
        "implicit",
        "--login",
        LOGIN,
        "--backend",
        backend,
        *extra,
    ]


def _verbs(server: FakeImapServer) -> list[str]:
    return [c.verb for c in server.commands]


def _unwritten(env: Env) -> None:
    assert parse(env.config.read_text(encoding="utf-8")).accounts == {}
    assert env.backend._store == {}


def test_stdin_adds_the_account_stores_the_secret_and_tests_read_only(
    env: Env, server: FakeImapServer
) -> None:
    result = env.run(*_manual(server, "--stdin"), input=PASSWORD + "\n")
    assert result.exit_code == 0, result.output
    assert env.backend.get(KEY).reveal() == PASSWORD
    account = parse(env.config.read_text(encoding="utf-8")).accounts["work"]
    assert (account.host, account.port, account.tls) == ("127.0.0.1", server.port, "implicit")
    verbs = _verbs(server)
    assert verbs.count("LOGIN") + verbs.count("AUTHENTICATE") == 1
    assert "EXAMINE" in verbs
    assert set(verbs) <= {"CAPABILITY", "LOGIN", "AUTHENTICATE", "EXAMINE", "LOGOUT", "NOOP"}
    assert PASSWORD not in result.output
    assert PASSWORD not in env.config.read_text(encoding="utf-8")
    assert all(
        PASSWORD not in p.read_text(errors="replace")
        for p in env.data_dir.rglob("*")
        if p.is_file()
    )


def test_the_tty_flow_prompts_for_the_entries_and_the_password_twice(
    env: Env, server: FakeImapServer, tty: Tty
) -> None:
    tty(True)
    answers = f"work\nnone\n127.0.0.1\nimplicit\n{LOGIN}\nkeyring\n"
    result = env.run("setup", "--port", str(server.port), input=answers)
    assert result.exit_code == 0, result.output
    assert env.prompts == ["Password: ", "Repeat: "]
    assert env.backend.get(KEY).reveal() == PASSWORD
    assert PASSWORD not in result.output


def test_a_piped_stdin_without_the_flag_is_refused_before_getpass(
    env: Env, server: FakeImapServer, tty: Tty
) -> None:
    tty(False)
    result = env.run(*_manual(server), input=PASSWORD)
    assert result.exit_code != 0
    assert env.prompts == []
    assert server.connections == 0
    _unwritten(env)
    assert PASSWORD not in result.output


@pytest.mark.parametrize(
    "variables",
    [
        {"CLAUDECODE": "1"},
        {"CLAUDE_CODE_CHILD_SESSION": "1"},
        {"CLAUDE_CODE_CHILD_SESSION": ""},
        {"CLAUDECODE": "1", "CLAUDE_CODE_CHILD_SESSION": "1"},
    ],
)
def test_stdin_is_refused_under_the_agent_variables(
    env: Env, server: FakeImapServer, monkeypatch: pytest.MonkeyPatch, variables: dict[str, str]
) -> None:
    for name, value in variables.items():
        monkeypatch.setenv(name, value)
    result = env.run(*_manual(server, "--stdin"), input=PASSWORD + "\n")
    assert result.exit_code != 0
    assert server.connections == 0
    _unwritten(env)
    assert PASSWORD not in result.output


def test_the_tty_prompt_works_under_the_agent_variables(
    env: Env, server: FakeImapServer, tty: Tty, monkeypatch: pytest.MonkeyPatch
) -> None:
    tty(True)
    monkeypatch.setenv("CLAUDECODE", "1")
    assert env.run(*_manual(server)).exit_code == 0


@pytest.mark.parametrize(
    "raw",
    [b"", b"\n", b"line1\nline2\n", b"a\x00b\n", b"\xff\xfe\n", b"x" * 100_000 + b"\n"],
)
def test_an_unstorable_secret_is_refused_and_nothing_is_written_or_sent(
    env: Env, server: FakeImapServer, raw: bytes
) -> None:
    result = env.run(*_manual(server, "--stdin"), input=raw)
    assert result.exit_code != 0
    assert server.connections == 0
    _unwritten(env)


def test_a_missing_option_under_stdin_is_refused_without_reading_it_as_a_prompt(
    env: Env, server: FakeImapServer
) -> None:
    result = env.run("setup", "--stdin", "--account", "work", input=PASSWORD + "\n")
    assert result.exit_code != 0
    assert PASSWORD not in result.output
    _unwritten(env)


def test_a_rejected_login_is_sent_once_and_the_account_stays_saved(
    env: Env, server: FakeImapServer
) -> None:
    server.on("LOGIN", ["{tag} NO rejected\r\n"])
    result = env.run(*_manual(server, "--stdin"), input=PASSWORD + "\n")
    assert result.exit_code != 0
    assert "not retried" in result.output
    assert _verbs(server).count("LOGIN") == 1
    assert "work" in parse(env.config.read_text(encoding="utf-8")).accounts
    assert AuthMarkers(env.data_dir).blocked(KEY) == "rejected"
    assert PASSWORD not in result.output


def test_a_preset_supplies_host_and_tls(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    env.config.write_text("schema_version = 1\n", encoding="utf-8")
    monkeypatch.setattr(setup_cli, "_test", lambda *args: None)
    result = env.run(
        "setup",
        "--stdin",
        "--account",
        "work",
        "--preset",
        "hetzner",
        "--login",
        LOGIN,
        "--backend",
        "keyring",
        input=PASSWORD + "\n",
    )
    assert result.exit_code == 0, result.output
    table = tomllib.loads(env.config.read_text(encoding="utf-8"))["accounts"]["work"]
    assert table["preset"] == "hetzner"
    assert "host" not in table


def test_an_existing_account_is_not_overwritten(env: Env) -> None:
    result = env.run("setup", "--stdin", "--account", "work", input=PASSWORD + "\n")
    assert result.exit_code != 0
    assert env.backend._store == {}


@pytest.mark.parametrize(
    ("table", "reason"),
    [
        ("[smtp]", "this feature cannot be enabled in this version"),
        ("[accounts.other.write]", "enabled = true needs at least one operation"),
    ],
)
def test_a_config_enabling_smtp_or_a_write_with_no_operation_is_refused(
    env: Env, server: FakeImapServer, table: str, reason: str
) -> None:
    other = 'host = "imap.example.com"\ntls = "implicit"\nlogin = "user@example.com"\n'
    env.config.write_text(
        f"schema_version = 1\n[accounts.other]\n{other}{table}\nenabled = true\n",
        encoding="utf-8",
    )
    result = env.run(*_manual(server, "--stdin"), input=PASSWORD + "\n")
    assert result.exit_code != 0
    assert reason in result.output
    assert server.connections == 0
    assert env.backend._store == {}


def test_setup_never_writes_an_enabled_write_or_smtp_section(
    env: Env, server: FakeImapServer
) -> None:
    assert env.run(*_manual(server, "--stdin"), input=PASSWORD + "\n").exit_code == 0
    text = tomllib.loads(env.config.read_text(encoding="utf-8"))
    assert not text.get("smtp", {}).get("enabled")
    assert not text["accounts"]["work"].get("write", {}).get("enabled")


@pytest.mark.parametrize("break_hook", BREAKS)
def test_r5_a_removed_or_reshaped_hook_or_maxline_makes_setup_refuse_to_connect(
    env: Env,
    server: FakeImapServer,
    monkeypatch: pytest.MonkeyPatch,
    break_hook: Callable[[pytest.MonkeyPatch], None],
) -> None:
    break_hook(monkeypatch)
    result = env.run(*_manual(server, "--stdin"), input=PASSWORD + "\n")
    assert result.exit_code != 0
    assert "hooks are unavailable" in result.output
    assert server.connections == 0
    assert not {"LOGIN", "AUTHENTICATE"} & set(_verbs(server))
    assert PASSWORD not in result.output


def _tool(directory: Path, name: str) -> str:
    path = directory / (name + (".bat" if sys.platform == "win32" else ""))
    path.write_text("#!/bin/sh\n", encoding="utf-8")
    path.chmod(0o755)
    return str(path)


def _command_args(server: FakeImapServer, get: str, set_: str) -> list[str]:
    return [
        *_manual(server, "--stdin", backend="command"),
        "--get-command",
        get,
        "--set-command",
        set_,
    ]


def test_a_command_backend_must_resolve_to_an_absolute_executable(
    env: Env, server: FakeImapServer
) -> None:
    args = _command_args(server, "no-such-tool-mailferret show x", "no-such-tool-mailferret set x")
    result = env.run(*args, input=PASSWORD + "\n")
    assert result.exit_code == 1
    assert "not found on PATH" in result.output
    assert server.connections == 0
    _unwritten(env)


def test_a_command_backend_is_saved_with_absolute_argv_and_the_pass_recipe_env(
    env: Env, server: FakeImapServer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tools = tmp_path / "tools"
    tools.mkdir()
    pass_path = _tool(tools, "pass")
    monkeypatch.setenv("PATH", f"{tools}{os.pathsep}{os.environ['PATH']}")
    result = env.run(
        *_command_args(server, "pass show mailferret/work", "pass insert --force mailferret/work"),
        input=PASSWORD + "\n",
    )
    assert result.exit_code == 0, result.output
    table = tomllib.loads(env.config.read_text(encoding="utf-8"))["accounts"]["work"]
    command = table["credential_command"]
    assert os.path.normcase(command["get"][0]) == os.path.normcase(pass_path)
    assert command["get"][1:] == ["show", "mailferret/work"]
    assert os.path.normcase(command["set"][0]) == os.path.normcase(pass_path)
    if sys.platform != "win32":
        assert command["env"] == {"PASSWORD_STORE_GPG_OPTS": "--pinentry-mode=error"}
    assert PASSWORD not in env.config.read_text(encoding="utf-8")


def test_a_non_pass_command_gets_no_recipe_env(
    env: Env, server: FakeImapServer, tmp_path: Path
) -> None:
    get, set_ = _tool(tmp_path, "get-tool"), _tool(tmp_path, "set-tool")
    assert env.run(*_command_args(server, get, set_), input=PASSWORD + "\n").exit_code == 0
    command = tomllib.loads(env.config.read_text(encoding="utf-8"))["accounts"]["work"][
        "credential_command"
    ]
    assert "env" not in command


def test_stdin_with_a_get_only_command_is_refused_off_a_tty(
    env: Env, server: FakeImapServer, tmp_path: Path
) -> None:
    get = _tool(tmp_path, "get-tool")
    result = env.run(*_command_args(server, get, ""), input=PASSWORD + "\n")
    assert result.exit_code != 0
    assert "stdin is not a terminal" in result.output
    assert server.connections == 0
    assert not check_binding(env.data_dir, KEY)
    _unwritten(env)


def _get_only(server: FakeImapServer, tmp_path: Path) -> list[str]:
    get = _tool(tmp_path, "get-tool")
    return [*_manual(server, backend="command"), "--get-command", get, "--set-command", ""]


def test_a_get_only_bind_is_confirmed_on_the_tty_then_saved(
    env: Env, server: FakeImapServer, tty: Tty, tmp_path: Path
) -> None:
    tty(True)
    env.backend.set(KEY, Secret(PASSWORD))
    result = env.run(*_get_only(server, tmp_path), input="y\n")
    assert result.exit_code == 0, result.output
    assert check_binding(env.data_dir, KEY)
    assert "work" in parse(env.config.read_text(encoding="utf-8")).accounts


@pytest.mark.parametrize("answer", ["n\n", "\n"])
def test_a_declined_or_empty_bind_confirmation_changes_nothing(
    env: Env, server: FakeImapServer, tty: Tty, tmp_path: Path, answer: str
) -> None:
    tty(True)
    env.backend.set(KEY, Secret(PASSWORD))
    result = env.run(*_get_only(server, tmp_path), input=answer)
    assert result.exit_code != 0
    assert "nothing changed" in result.output
    assert not check_binding(env.data_dir, KEY)
    assert server.connections == 0
    assert tomllib.loads(env.config.read_text(encoding="utf-8")).get("accounts", {}) == {}


@pytest.mark.parametrize("variables", [{"CLAUDECODE": "1"}, {"CLAUDE_CODE_CHILD_SESSION": ""}])
def test_a_get_only_bind_is_refused_under_the_agent_variables(
    env: Env,
    server: FakeImapServer,
    tty: Tty,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    variables: dict[str, str],
) -> None:
    tty(True)
    for name, value in variables.items():
        monkeypatch.setenv(name, value)
    env.backend.set(KEY, Secret(PASSWORD))
    result = env.run(*_get_only(server, tmp_path), input="y\n")
    assert result.exit_code != 0
    assert "refused inside Claude Code" in result.output
    assert not check_binding(env.data_dir, KEY)
    assert server.connections == 0
    assert tomllib.loads(env.config.read_text(encoding="utf-8")).get("accounts", {}) == {}


def test_a_failed_config_write_removes_the_binding_and_connects_nowhere(
    env: Env,
    server: FakeImapServer,
    tty: Tty,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(*_: object) -> None:
        raise OSError

    tty(True)
    env.backend.set(KEY, Secret(PASSWORD))
    monkeypatch.setattr(setup_cli, "write", broken)
    result = env.run(*_get_only(server, tmp_path), input="y\n")
    assert result.exit_code != 0
    assert "cannot write the config" in result.output
    assert not check_binding(env.data_dir, KEY)
    assert server.connections == 0


def test_a_failed_config_write_keeps_its_text_when_the_binding_cannot_be_removed(
    env: Env,
    server: FakeImapServer,
    tty: Tty,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(*_: object) -> None:
        raise OSError

    def stuck(*_: object) -> None:
        raise CredentialBackendError

    tty(True)
    env.backend.set(KEY, Secret(PASSWORD))
    monkeypatch.setattr(setup_cli, "write", broken)
    monkeypatch.setattr(auth_cli, "remove_binding", stuck)
    result = env.run(*_get_only(server, tmp_path), input="y\n")
    assert result.exit_code != 0
    assert "cannot write the config file" in result.output
    assert "could not be removed" in result.output
    assert server.connections == 0


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (r"C:\Users\me\bin\get-tool.exe show x", [r"C:\Users\me\bin\get-tool.exe", "show", "x"]),
        (
            r'"C:\Program Files\Pass\pass.exe" show x',
            [r"C:\Program Files\Pass\pass.exe", "show", "x"],
        ),
        ("'C:\\a b\\t.exe' -x", ["C:\\a b\\t.exe", "-x"]),
    ],
)
def test_windows_splitting_keeps_backslash_paths(text: str, expected: list[str]) -> None:
    assert setup_cli.split_command(text, posix=False) == expected


@pytest.mark.parametrize(
    "text", ['"C:\\a\\t.exe show', 'C:\\a\\t"x.exe show', "a 'b", '"a"b show', "'a'b"]
)
def test_windows_splitting_fails_closed_on_ambiguous_quotes(text: str) -> None:
    with pytest.raises(ValueError):
        setup_cli.split_command(text, posix=False)


def test_posix_splitting_still_unquotes() -> None:
    assert setup_cli.split_command("'/a b/t' -x", posix=True) == ["/a b/t", "-x"]


def test_stdin_is_refused_on_a_terminal(env: Env, server: FakeImapServer, tty: Tty) -> None:
    tty(True)
    result = env.run(*_manual(server, "--stdin"), input=PASSWORD + "\n")
    assert result.exit_code != 0
    assert "hidden prompt" in result.output
    assert server.connections == 0
    _unwritten(env)


def _saved(env: Env) -> dict[str, Any]:
    accounts: dict[str, Any] = tomllib.loads(env.config.read_text(encoding="utf-8"))["accounts"]
    return accounts


@pytest.fixture
def no_test(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(setup_cli, "_test", lambda *args: None)


def test_an_invalid_account_id_is_asked_again_with_the_full_rule(
    env: Env, tty: Tty, no_test: None
) -> None:
    tty(True)
    env.config.write_text("schema_version = 1\n", encoding="utf-8")
    answers = f"Work\n-x\n{'a' * 33}\nwork\nnone\nimap.example.com\nimplicit\n\n{LOGIN}\nkeyring\n"
    result = env.run("setup", input=answers)
    assert result.exit_code == 0, result.output
    assert result.output.count("an account id must start with a lowercase letter or digit") == 3
    assert "at most 32 characters" in result.output
    assert "work" in _saved(env)
    assert PASSWORD not in result.output


def test_an_existing_account_id_is_asked_again(env: Env, tty: Tty, no_test: None) -> None:
    tty(True)
    answers = f"work\nother\nnone\nimap.example.com\nimplicit\n\n{LOGIN}\nkeyring\n"
    result = env.run("setup", input=answers)
    assert result.exit_code == 0, result.output
    assert "account work exists" in result.output
    assert "other" in _saved(env)


@pytest.mark.parametrize("flag_value", ["Work", "a" * 33, "-x"])
def test_an_invalid_account_id_flag_fails_fast_with_the_rule(
    env: Env, tty: Tty, flag_value: str
) -> None:
    tty(True)
    result = env.run("setup", "--account", flag_value, input="work\n")
    assert result.exit_code == 1
    assert "at most 32 characters" in result.output
    assert env.prompts == []
    assert list(_saved(env)) == ["work"]


def test_a_preset_login_rule_is_asked_again_at_the_login_prompt(
    env: Env, tty: Tty, no_test: None
) -> None:
    tty(True)
    env.config.write_text("schema_version = 1\n", encoding="utf-8")
    result = env.run("setup", input=f"work\nhetzner\nplain\n{LOGIN}\nkeyring\n")
    assert result.exit_code == 0, result.output
    assert "preset 'hetzner' needs the full address as login" in result.output
    assert _saved(env)["work"]["login"] == LOGIN
    assert env.prompts == ["Password: ", "Repeat: "]
    assert PASSWORD not in result.output


def test_a_preset_login_rule_fails_fast_under_stdin(env: Env) -> None:
    env.config.write_text("schema_version = 1\n", encoding="utf-8")
    result = env.run(
        "setup", "--stdin", "--account", "work", "--preset", "hetzner", "--login", "plain",
        "--backend", "keyring", input=PASSWORD + "\n",
    )  # fmt: skip
    assert result.exit_code == 1
    assert "needs the full address as login" in result.output
    _unwritten(env)
    assert PASSWORD not in result.output


@pytest.mark.parametrize(("wsl", "answer"), [(True, "-"), (False, "-"), (False, "")])
def test_the_set_command_prompt_can_be_answered_to_mean_none(
    env: Env,
    server: FakeImapServer,
    tty: Tty,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    wsl: bool,
    answer: str,
) -> None:
    tty(True)
    monkeypatch.setattr(setup_cli, "is_wsl", lambda: wsl)
    env.backend.set(KEY, Secret(PASSWORD))
    get = _tool(tmp_path, "get-tool")
    args = [*_manual(server, backend="command"), "--get-command", get]
    result = env.run(*args, input=f"{answer}\ny\n")
    assert result.exit_code == 0, result.output
    assert (
        "set command (reads the secret from stdin; `-` if you store it yourself)" in result.output
    )
    assert "set" not in _saved(env)["work"]["credential_command"]
    assert check_binding(env.data_dir, KEY)


def test_a_set_command_given_at_the_prompt_is_kept(
    env: Env, server: FakeImapServer, tty: Tty, tmp_path: Path
) -> None:
    tty(True)
    get, set_ = _tool(tmp_path, "get-tool"), _tool(tmp_path, "set-tool")
    args = [*_manual(server, backend="command"), "--get-command", get]
    result = env.run(*args, input=f"{set_}\n{PASSWORD}\n{PASSWORD}\n")
    assert result.exit_code == 0, result.output
    assert "set" in _saved(env)["work"]["credential_command"]


def test_stdin_defaults_the_preset_to_generic(env: Env, server: FakeImapServer) -> None:
    args = [
        a for a in _manual(server, "--stdin") if a not in ("--preset", "none", "--tls", "implicit")
    ]
    result = env.run(*args, input=PASSWORD + "\n")
    assert result.exit_code == 0, result.output
    assert _saved(env)["work"]["preset"] == "generic"


def test_the_manual_preset_asks_for_the_port_and_keeps_only_a_non_default(
    env: Env, tty: Tty, no_test: None
) -> None:
    tty(True)
    env.config.write_text("schema_version = 1\n", encoding="utf-8")
    base = "none\nimap.example.com\nstarttls\n"
    first = env.run("setup", input=f"one\n{base}1143\n{LOGIN}\nkeyring\n")
    assert first.exit_code == 0, first.output
    second = env.run("setup", input=f"two\n{base}\n{LOGIN}\nkeyring\n")
    assert second.exit_code == 0, second.output
    accounts = _saved(env)
    assert accounts["one"]["port"] == 1143
    assert "port" not in accounts["two"]
    assert "[143]" in second.output


def test_a_named_preset_asks_for_neither_tls_nor_port(env: Env, tty: Tty, no_test: None) -> None:
    tty(True)
    env.config.write_text("schema_version = 1\n", encoding="utf-8")
    result = env.run("setup", input=f"work\ngeneric\nimap.example.com\n{LOGIN}\nkeyring\n")
    assert result.exit_code == 0, result.output
    assert "tls" not in result.output
    assert "port" not in result.output


def test_the_help_says_how_to_set_tls_and_port(env: Env) -> None:
    result = env.runner.invoke(setup_cli.setup, ["--help"])
    text = " ".join(result.output.split())
    assert "`none` to choose TLS mode and port" in text
    assert "Overrides the preset's TLS mode" in text
    assert "Overrides the preset's port" in text
