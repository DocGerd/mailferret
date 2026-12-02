"""The no-accounts note goes to stderr only, and only when no account is configured."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from mailferret.server import serve as serve_module

NOTE = (
    "no accounts configured; run `uvx mailferret setup` (`mailferret setup` if installed as a tool)"
)


class _Runtime:
    def close(self) -> None:
        return None


class _Server:
    def run(self, transport: str) -> None:
        return None


@pytest.fixture(autouse=True)
def _stubbed_server(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(serve_module, "configure_logging", lambda level: None)
    monkeypatch.setattr(serve_module, "build_runtime", lambda config: _Runtime())
    monkeypatch.setattr(serve_module, "build_server", lambda runtime: _Server())


def _serve(config_text: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> Any:
    config = tmp_path / "config.toml"
    config.write_text(config_text, encoding="utf-8")
    serve_module.serve(config)
    return capsys.readouterr()


def test_no_accounts_writes_the_note_once_to_stderr(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    seen = _serve("schema_version = 1\n", tmp_path, capsys)
    assert seen.err.count(NOTE) == 1
    assert seen.out == ""


def test_a_configured_account_writes_no_note(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    text = (
        "schema_version = 1\n[accounts.work]\n"
        'host = "imap.example.com"\ntls = "implicit"\nlogin = "user@example.com"\n'
    )
    seen = _serve(text, tmp_path, capsys)
    assert NOTE not in seen.err
    assert seen.out == ""
