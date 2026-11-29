"""R5 from `serve`: a missing hook refuses to connect, so no login leaves."""

from __future__ import annotations

import asyncio
import imaplib
import json
from collections.abc import Iterator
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


def test_serve_refuses_to_connect_when_an_imaplib_hook_is_missing(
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
    monkeypatch.delattr(imaplib.IMAP4, "_new_tag")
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
    assert fake.connections == 0
    assert not any(c.verb in {"LOGIN", "AUTHENTICATE"} for c in fake.commands)
