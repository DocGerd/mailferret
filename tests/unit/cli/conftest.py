from __future__ import annotations

import getpass
import importlib
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner, Result

from mailferret.cli import main
from mailferret.cli.context import Deps
from mailferret.credentials.memory import MemoryBackend

auth_cli = importlib.import_module("mailferret.cli.auth")
terminal = importlib.import_module("mailferret.cli.terminal")
LOGIN = "user@example.com"
HOST = "imap.example.com"
PASSWORD = "pw-secret-canary"  # noqa: S105  # pii-check: ignore

CONFIG = f"""\
schema_version = 1

[accounts.work]
host = "{HOST}"
tls = "implicit"
login = "{LOGIN}"
"""


@dataclass
class Env:
    runner: CliRunner
    config: Path
    data_dir: Path
    backend: MemoryBackend
    prompts: list[str]

    def run(
        self, *args: str, input: str | bytes | None = None, memory: bool = True, **kwargs: Any
    ) -> Result:
        deps = Deps(self.data_dir, (lambda *_: self.backend) if memory else Deps().backend_factory)
        result = self.runner.invoke(
            main, [*args, "--config", str(self.config)], obj=deps, input=input, **kwargs
        )
        assert result.exception is None or isinstance(result.exception, SystemExit), (
            f"the command crashed: {result.exception!r}"
        )
        return result


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name in ("CLAUDECODE", "CLAUDE_CODE_CHILD_SESSION", "MAILFERRET_CONFIG"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg-data"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    monkeypatch.setenv("PYTHON_KEYRING_BACKEND", "keyring.backends.fail.Keyring")


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Env]:
    config = tmp_path / "config.toml"
    config.write_text(CONFIG, encoding="utf-8")
    prompts: list[str] = []

    def fake_getpass(prompt: str = "") -> str:
        prompts.append(prompt)
        return PASSWORD

    monkeypatch.setattr(getpass, "getpass", fake_getpass)
    yield Env(CliRunner(), config, tmp_path / "data", MemoryBackend(), prompts)


@pytest.fixture
def tty(monkeypatch: pytest.MonkeyPatch) -> Callable[[bool], None]:
    def set_tty(value: bool) -> None:
        monkeypatch.setattr(terminal, "is_tty", lambda: value)
        # No real terminal under CliRunner, so there is nothing to discard.
        monkeypatch.setattr(terminal, "discard_pending_input", lambda: None)
        monkeypatch.setattr(terminal, "input_pending", lambda: False)
        monkeypatch.setattr(terminal, "APPROVE_QUIET_SECONDS", 0)

    return set_tty
