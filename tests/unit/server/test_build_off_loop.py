"""The result build is CPU work and must not run on the event loop."""

from __future__ import annotations

import asyncio
import threading
from typing import Any

import pytest
from mcp import Client

from mailferret.server import app
from tests.support.imap_fake import FakeImapServer
from tests.unit.server.conftest import Make

TOOLS = ["list_accounts", "list_folders"]


async def _call(make: Make, fake: FakeImapServer, name: str) -> Any:
    async with Client(make({"one": fake}).mcp) as client:
        return await client.call_tool(name, {})


@pytest.mark.parametrize("tool", TOOLS)
def test_the_build_runs_off_the_loop_while_the_loop_serves_other_work(
    make: Make, fake: FakeImapServer, monkeypatch: pytest.MonkeyPatch, tool: str
) -> None:
    real = app.build_result
    loop_thread: list[int] = []
    build_thread: list[int] = []
    loop_ran = threading.Event()
    waited: list[bool] = []

    def build(*args: Any, **kwargs: Any) -> Any:
        build_thread.append(threading.get_ident())
        # list_accounts has no IMAP wait, so a build on the loop thread never sees this set;
        # for list_folders the timer may fire earlier and the thread check is what discriminates.
        waited.append(loop_ran.wait(timeout=2))
        return real(*args, **kwargs)

    async def main() -> Any:
        loop_thread.append(threading.get_ident())
        asyncio.get_running_loop().call_later(0.05, loop_ran.set)
        return await _call(make, fake, tool)

    monkeypatch.setattr(app, "build_result", build)
    result = asyncio.run(main())
    assert not result.is_error
    assert build_thread and build_thread != loop_thread * len(build_thread)
    assert waited == [True] * len(waited)


@pytest.mark.parametrize("tool", TOOLS)
def test_an_error_in_the_build_still_yields_an_error_result(
    make: Make, fake: FakeImapServer, monkeypatch: pytest.MonkeyPatch, tool: str
) -> None:
    def boom(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("boom")

    monkeypatch.setattr(app, "build_result", boom)
    result = asyncio.run(_call(make, fake, tool))
    text = str(result.content[0].text)
    assert result.is_error and text.startswith("[server_error]")
    assert "boom" not in text
