from __future__ import annotations

import asyncio
import imaplib
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from mcp import Client
from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult

from mailferret.config import Account, Config
from mailferret.credentials import EntryKey, Secret
from mailferret.credentials.memory import MemoryBackend
from mailferret.limits import Limits
from mailferret.server.app import build_server
from mailferret.server.runtime import Runtime, build_runtime
from tests.support.imap_fake import FakeImapServer, TlsMaterial

CAPS = ["IMAP4rev1", "SORT", "UIDPLUS", "AUTH=PLAIN", "ID"]
LOGIN = "user@example.com"
HOST = "127.0.0.1"


@pytest.fixture(autouse=True)
def _restore_maxline() -> Iterator[None]:
    saved = imaplib._MAXLINE  # type: ignore[attr-defined]
    yield
    imaplib._MAXLINE = saved  # type: ignore[attr-defined]


@pytest.fixture
def fake(tls_material: TlsMaterial) -> Iterator[FakeImapServer]:
    with FakeImapServer(tls=tls_material, implicit_tls=True, capabilities=CAPS) as srv:
        yield srv


@pytest.fixture
def fake_other(tls_material: TlsMaterial) -> Iterator[FakeImapServer]:
    with FakeImapServer(tls=tls_material, implicit_tls=True, capabilities=CAPS) as srv:
        yield srv


def account_config(
    server: FakeImapServer, tls_material: TlsMaterial, **extra: Any
) -> dict[str, Any]:
    return {
        "host": HOST,
        "port": server.port,
        "tls": "implicit",
        "login": LOGIN,
        "ca_file": str(tls_material.cert_file),
        "aliases": {"domains": ["example.com"]},
        **extra,
    }


@dataclass
class Harness:
    runtime: Runtime
    mcp: MCPServer
    backend: MemoryBackend
    keys: dict[str, EntryKey] = field(default_factory=dict)

    def call(self, name: str, arguments: Mapping[str, Any] | None = None) -> CallToolResult:
        async def go() -> CallToolResult:
            async with Client(self.mcp) as client:
                return await client.call_tool(name, dict(arguments or {}))

        return asyncio.run(go())

    def text(self, name: str, arguments: Mapping[str, Any] | None = None) -> str:
        result = self.call(name, arguments)
        assert result.content and hasattr(result.content[0], "text")
        return str(result.content[0].text)


Make = Callable[..., Harness]


@pytest.fixture
def make(tmp_path: Path, tls_material: TlsMaterial) -> Iterator[Make]:
    built: list[Runtime] = []

    def factory(
        accounts: Mapping[str, FakeImapServer],
        *,
        stored: tuple[str, ...] | None = None,
        default: str | None = None,
        limits: Limits | None = None,
        extra: Mapping[str, Any] | None = None,
        config_limits: Mapping[str, int] | None = None,
    ) -> Harness:
        config = Config.model_validate(
            {
                "accounts": {
                    name: account_config(server, tls_material, **(extra or {}))
                    for name, server in accounts.items()
                },
                **({"default_account": default} if default else {}),
                **({"limits": dict(config_limits)} if config_limits else {}),
            }
        )
        backend = MemoryBackend()
        keys: dict[str, EntryKey] = {}
        for name in accounts if stored is None else stored:
            keys[name] = EntryKey(name, LOGIN, HOST)
            backend.set(keys[name], Secret("secret"))

        def backend_factory(_id: str, _account: Account, _dir: Path, _limits: Limits) -> Any:
            return backend

        runtime = build_runtime(config, data_dir=tmp_path / "data", backend_factory=backend_factory)
        built.append(runtime)
        return Harness(runtime, build_server(runtime), backend, keys)

    yield factory
    for runtime in built:
        runtime.close()
