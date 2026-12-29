"""R5 from `serve`: a missing hook refuses to connect, so no login leaves."""

from __future__ import annotations

import asyncio
import imaplib
import json
import sys
import types
from collections.abc import Callable, Iterator
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner
from mcp import Client

from mailferret.cli import main
from mailferret.credentials import EntryKey, Secret
from mailferret.credentials.memory import MemoryBackend
from mailferret.server import serve as serve_module
from tests.support.imap_fake import FakeImapServer, TlsMaterial

LOGIN = "user@example.com"
HOST = "127.0.0.1"


@pytest.fixture
def fake(tls_material: TlsMaterial) -> Iterator[FakeImapServer]:
    with FakeImapServer(
        tls=tls_material, implicit_tls=True, capabilities=["IMAP4rev1", "AUTH=PLAIN"]
    ) as srv:
        yield srv


HOOKS = ["_new_tag", "send", "_command", "read", "readline", "_command_complete", "_log"]


def _reshaped(self: Any, extra: object) -> None:  # pragma: no cover - never called
    raise AssertionError


def _remove(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delattr(imaplib.IMAP4, name)


def _reshape(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(imaplib.IMAP4, name, _reshaped)


def _maxline_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delattr(imaplib, "_MAXLINE")


def _maxline_text(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(imaplib, "_MAXLINE", "1")


BREAKS = [
    *[pytest.param(partial(_remove, n), id=f"remove-{n}") for n in HOOKS],
    *[pytest.param(partial(_reshape, n), id=f"reshape-{n}") for n in HOOKS],
    pytest.param(_maxline_missing, id="maxline-missing"),
    pytest.param(_maxline_text, id="maxline-not-int"),
]


@pytest.mark.parametrize("break_hook", BREAKS)
def test_serve_refuses_to_connect_when_a_hook_is_missing_or_reshaped(
    break_hook: Callable[[pytest.MonkeyPatch], None],
    fake: FakeImapServer,
    tls_material: TlsMaterial,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = tmp_path / "config.toml"
    config.write_text(
        "schema_version = 1\n[accounts.work]\n"
        f'host = "{HOST}"\nport = {fake.port}\ntls = "implicit"\nlogin = "{LOGIN}"\n'
        f"ca_file = {json.dumps(str(tls_material.cert_file))}\n",
        encoding="utf-8",
    )
    backend = MemoryBackend()
    backend.set(EntryKey("work", LOGIN, HOST), Secret("secret"))
    monkeypatch.setattr(
        serve_module,
        "build_runtime",
        partial(
            serve_module.build_runtime,
            data_dir=tmp_path / "data",
            backend_factory=lambda *_: backend,
        ),
    )
    break_hook(monkeypatch)
    outcome: list[tuple[bool, str]] = []

    class _Server:
        def __init__(self, mcp: Any) -> None:
            self._mcp = mcp

        def run(self, transport: str) -> None:
            async def go() -> None:
                async with Client(self._mcp) as client:
                    result = await client.call_tool("list_folders", {"account": "work"})
                    outcome.append((bool(result.is_error), str(result.content[0].text)))  # type: ignore[union-attr]

            asyncio.run(go())

    real_build = serve_module.build_server
    monkeypatch.setattr(serve_module, "build_server", lambda runtime: _Server(real_build(runtime)))

    result = CliRunner().invoke(main, ["serve", "--config", str(config)])
    assert result.exit_code == 0, result.output
    assert outcome and outcome[0][0]
    assert "hooks are unavailable" in outcome[0][1]
    assert fake.connections == 0
    assert not any(c.verb in {"LOGIN", "AUTHENTICATE"} for c in fake.commands)


def test_serve_refuses_when_a_write_module_is_loaded(monkeypatch: pytest.MonkeyPatch) -> None:
    def never(*_: object, **__: object) -> None:
        raise AssertionError("config loaded")

    monkeypatch.setattr(serve_module, "load", never)
    monkeypatch.setitem(sys.modules, "mailferret.writer_x", types.ModuleType("mailferret.writer_x"))
    result = CliRunner().invoke(main, ["serve"])
    assert result.exit_code == 1
    assert "refusing to serve" in result.output
    assert "mailferret.writer_x" in result.output


def test_an_explicit_missing_config_is_refused_before_serving(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def never(*_: object, **__: object) -> None:
        raise AssertionError("served")

    monkeypatch.setattr(serve_module, "build_runtime", never)
    missing = tmp_path / "missing.toml"
    result = CliRunner().invoke(main, ["serve", "--config", str(missing)])
    assert result.exit_code != 0
    assert str(missing) in result.output
    assert "--config or MAILFERRET_CONFIG" in result.output
    monkeypatch.setenv("MAILFERRET_CONFIG", str(missing))
    assert CliRunner().invoke(main, ["serve"]).exit_code != 0


def test_a_control_character_in_the_config_path_is_not_echoed(tmp_path: Path) -> None:
    hostile = str(tmp_path / "x\x1b]0;pwned\x07y.toml")
    for args, env in ((["--config", hostile], None), ([], {"MAILFERRET_CONFIG": hostile})):
        result = CliRunner().invoke(main, ["serve", *args], env=env)
        assert result.exit_code != 0
        assert "\x1b" not in result.output and "\x07" not in result.output
        assert "x?]0;pwned?y.toml" in result.output


@pytest.mark.parametrize("args", [["--help"], ["serve", "--help"]])
def test_help_says_read_only_is_the_default_not_the_only_mode(args: list[str]) -> None:
    result = CliRunner().invoke(main, args, terminal_width=200)
    assert result.exit_code == 0
    assert "read-only by default" in " ".join(result.output.split())
