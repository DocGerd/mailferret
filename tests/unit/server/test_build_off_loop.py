"""The result build is CPU work and must not run on the event loop."""

from __future__ import annotations

import asyncio
import threading
import time
from typing import Any

import pytest
from mcp import Client

from mailferret.server import app
from tests.support.imap_fake import FakeImapServer
from tests.unit.server.conftest import Make

SLOW = 0.5


def _slow_build(seen: list[str], real: Any) -> Any:
    def build(*args: Any, **kwargs: Any) -> Any:
        seen.append(threading.current_thread().name)
        time.sleep(SLOW)
        return real(*args, **kwargs)

    return build


async def _call_with_ticks(make: Make, fake: FakeImapServer, name: str) -> tuple[Any, int]:
    harness = make({"one": fake})
    ticks = 0

    async def tick() -> None:
        nonlocal ticks
        while True:
            await asyncio.sleep(0.01)
            ticks += 1

    ticker = asyncio.create_task(tick())
    try:
        async with Client(harness.mcp) as client:
            result = await client.call_tool(name, {})
    finally:
        ticker.cancel()
    return result, ticks


@pytest.mark.parametrize("tool", ["list_accounts", "list_folders"])
def test_the_build_runs_off_the_loop_and_the_loop_stays_responsive(
    make: Make, fake: FakeImapServer, monkeypatch: pytest.MonkeyPatch, tool: str
) -> None:
    seen: list[str] = []
    monkeypatch.setattr(app, "build_result", _slow_build(seen, app.build_result))
    result, ticks = asyncio.run(_call_with_ticks(make, fake, tool))
    assert not result.is_error
    assert seen and threading.main_thread().name not in seen
    assert ticks >= SLOW / 0.01 / 4


@pytest.mark.parametrize("tool", ["list_accounts", "list_folders"])
def test_an_error_in_the_build_still_yields_an_error_result(
    make: Make, fake: FakeImapServer, monkeypatch: pytest.MonkeyPatch, tool: str
) -> None:
    def boom(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("boom")

    monkeypatch.setattr(app, "build_result", boom)
    result, _ticks = asyncio.run(_call_with_ticks(make, fake, tool))
    assert result.is_error
    assert str(result.content[0].text).startswith("[server_error]")  # type: ignore[union-attr]
