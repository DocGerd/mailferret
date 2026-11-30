"""`setup` (T-01, T-02, T-10, T-20, R5): same gate as `auth set`, a read-only connection test."""

from __future__ import annotations

import imaplib
import importlib
import tomllib
from collections.abc import Callable, Iterator

import pytest

from mailferret.auth import AuthMarkers
from mailferret.config import parse
from mailferret.credentials import EntryKey
from tests.support.imap_fake import FakeImapServer, TlsMaterial
from tests.unit.cli.conftest import LOGIN, PASSWORD, Env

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


def _manual(server: FakeImapServer, *extra: str) -> list[str]:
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
        "keyring",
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
    assert not {"SELECT", "STORE", "APPEND", "EXPUNGE", "COPY", "DELETE"} & set(verbs)
    assert PASSWORD not in result.output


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


@pytest.mark.parametrize("table", ["[smtp]", "[accounts.work.write]"])
def test_a_config_enabling_write_or_smtp_is_refused(
    env: Env, server: FakeImapServer, table: str
) -> None:
    env.config.write_text(f"schema_version = 1\n{table}\nenabled = true\n", encoding="utf-8")
    result = env.run(*_manual(server, "--stdin"), input=PASSWORD + "\n")
    assert result.exit_code != 0
    assert server.connections == 0
    assert env.backend._store == {}


def test_setup_never_writes_an_enabled_write_or_smtp_section(
    env: Env, server: FakeImapServer
) -> None:
    assert env.run(*_manual(server, "--stdin"), input=PASSWORD + "\n").exit_code == 0
    text = tomllib.loads(env.config.read_text(encoding="utf-8"))
    assert not text.get("smtp", {}).get("enabled")
    assert not text["accounts"]["work"].get("write", {}).get("enabled")


@pytest.mark.parametrize(
    "name", ["_new_tag", "send", "_command", "read", "readline", "_command_complete", "_log"]
)
def test_r5_a_missing_imaplib_hook_makes_setup_refuse_to_connect(
    env: Env, server: FakeImapServer, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    monkeypatch.delattr(imaplib.IMAP4, name)
    result = env.run(*_manual(server, "--stdin"), input=PASSWORD + "\n")
    assert result.exit_code != 0
    assert "hooks are unavailable" in result.output
    assert server.connections == 0
    assert PASSWORD not in result.output


def test_r5_a_changed_maxline_makes_setup_refuse_to_connect(
    env: Env, server: FakeImapServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(imaplib, "_MAXLINE", "1000000")
    result = env.run(*_manual(server, "--stdin"), input=PASSWORD + "\n")
    assert result.exit_code != 0
    assert server.connections == 0


def test_a_command_backend_must_resolve_to_an_absolute_executable(
    env: Env, server: FakeImapServer
) -> None:
    result = env.run(
        *_manual(server, "--stdin")[:-1],
        "command",
        "--get-command",
        "no-such-tool-mailferret show x",
        "--set-command",
        "no-such-tool-mailferret insert x",
        input=PASSWORD + "\n",
    )
    assert result.exit_code != 0
    _unwritten(env)
