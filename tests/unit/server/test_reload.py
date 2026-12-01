"""Additive reload from zero accounts only (A§2.3)."""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from typing import Any

from mcp import Client

from mailferret.config import Account, Config, ConfigError
from mailferret.credentials import EntryKey, Secret
from mailferret.credentials.memory import MemoryBackend
from mailferret.limits import Limits
from mailferret.server.app import build_server
from mailferret.server.errors import BAD_CONFIG, NO_ACCOUNTS
from mailferret.server.runtime import Runtime, RuntimeHolder, build_runtime
from tests.support.imap_fake import FakeImapServer, TlsMaterial
from tests.unit.server.conftest import HOST, LOGIN, account_config


def _runtime(
    tmp_path: Path, accounts: dict[str, Any], *, limits: dict[str, int] | None = None
) -> Runtime:
    config = Config.model_validate({"accounts": accounts, **({"limits": limits} if limits else {})})
    backend = MemoryBackend()
    for name in accounts:
        backend.set(EntryKey(name, LOGIN, HOST), Secret("secret"))

    def factory(_id: str, _account: Account, _dir: Path, _limits: Limits) -> Any:
        return backend

    return build_runtime(config, data_dir=tmp_path / "data", backend_factory=factory)


def _call(mcp: Any, name: str = "list_accounts") -> tuple[bool, str]:
    async def go() -> tuple[bool, str]:
        async with Client(mcp) as client:
            result = await client.call_tool(name, {})
            return bool(result.is_error), str(result.content[0].text)  # type: ignore[union-attr]

    return asyncio.run(go())


def _tool_names(mcp: Any) -> list[str]:
    async def go() -> list[str]:
        async with Client(mcp) as client:
            return [t.name for t in (await client.list_tools()).tools]

    return asyncio.run(go())


def test_the_next_call_after_an_account_appears_succeeds(
    tmp_path: Path, fake: FakeImapServer, tls_material: TlsMaterial
) -> None:
    empty = _runtime(tmp_path, {})
    gained = _runtime(tmp_path, {"one": account_config(fake, tls_material)})
    state: list[Runtime | None] = [None]
    mcp = build_server(RuntimeHolder(empty, lambda: state[0]))
    names = _tool_names(mcp)
    assert _call(mcp) == (True, f"[not_configured] {NO_ACCOUNTS}")
    state[0] = gained
    is_error, text = _call(mcp)
    assert not is_error and "one" in text
    assert _tool_names(mcp) == names
    gained.close()


def test_a_runtime_with_accounts_is_never_swapped(
    tmp_path: Path, fake: FakeImapServer, tls_material: TlsMaterial
) -> None:
    first = _runtime(tmp_path, {"one": account_config(fake, tls_material)})
    other = _runtime(tmp_path, {"two": account_config(fake, tls_material)})
    calls: list[int] = []

    def reload() -> Runtime | None:
        calls.append(1)
        return other

    holder = RuntimeHolder(first, reload)
    mcp = build_server(holder)
    assert "one" in _call(mcp)[1]
    assert holder.current is first and not calls
    first.close()


def test_a_removed_or_invalid_config_keeps_the_zero_account_runtime(tmp_path: Path) -> None:
    empty = _runtime(tmp_path, {})

    def invalid() -> Runtime | None:
        raise ConfigError("cannot read config: /secret/path/config.toml")

    holder = RuntimeHolder(empty, invalid)
    mcp = build_server(holder)
    is_error, text = _call(mcp)
    assert is_error and text == f"[not_configured] {BAD_CONFIG}"
    assert "/secret" not in text
    assert holder.current is empty
    holder = RuntimeHolder(empty, lambda: None)
    assert _call(build_server(holder)) == (True, f"[not_configured] {NO_ACCOUNTS}")
    assert holder.current is empty


def test_concurrent_refreshes_build_one_runtime(
    tmp_path: Path, fake: FakeImapServer, tls_material: TlsMaterial
) -> None:
    empty = _runtime(tmp_path, {})
    gained = _runtime(tmp_path, {"one": account_config(fake, tls_material)})
    built: list[int] = []
    gate = threading.Event()

    def reload() -> Runtime | None:
        built.append(1)
        gate.wait(timeout=5)
        return gained

    holder = RuntimeHolder(empty, reload)
    seen: list[Runtime] = []
    threads = [threading.Thread(target=lambda: seen.append(holder.refresh())) for _ in range(8)]
    for t in threads:
        t.start()
    gate.set()
    for t in threads:
        t.join(timeout=10)
    assert len(built) == 1
    assert seen == [gained] * 8
    gained.close()


def test_serve_reload_keeps_the_limits_from_start(tmp_path: Path, monkeypatch: Any) -> None:
    from mailferret.server import serve as serve_module

    config = tmp_path / "config.toml"
    config.write_text("schema_version = 1\n[limits]\nmax_page_size = 7\n", encoding="utf-8")
    captured: dict[str, Any] = {}

    class _Mcp:
        def run(self, transport: str) -> None:
            holder = captured["holder"]
            config.write_text(
                "schema_version = 1\n[limits]\nmax_page_size = 9\n[accounts.work]\n"
                'host = "imap.example.com"\ntls = "implicit"\nlogin = "user@example.com"\n',
                encoding="utf-8",
            )
            captured["after"] = holder.refresh()

    def build(holder: RuntimeHolder) -> _Mcp:
        captured["holder"] = holder
        captured["start"] = holder.current
        return _Mcp()

    monkeypatch.setattr(serve_module, "configure_logging", lambda level: None)
    monkeypatch.setattr(serve_module, "build_server", build)
    serve_module.serve(config)
    assert captured["after"] is not captured["start"]
    assert captured["after"].ids() == ["work"]
    assert captured["after"].limits == captured["start"].limits
    assert captured["after"].limits.max_page_size == 7
