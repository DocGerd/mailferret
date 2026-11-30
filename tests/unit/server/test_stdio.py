"""``mailferret serve`` over a real stdio pipe, with no config (A§2.3, T-20)."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

from mcp import Client, StdioServerParameters

from tests.unit.server.test_tools import READ_TOOLS

TIMEOUT_SECONDS = 30


def test_serve_lists_the_read_tools_and_answers_not_configured(tmp_path: Path) -> None:
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "mailferret", "serve"],
        env={**os.environ, "MAILFERRET_CONFIG": str(tmp_path / "missing.toml")},
    )

    async def go() -> tuple[set[str], bool, str]:
        async with Client(params) as client:
            listed = (await client.list_tools()).tools
            tools = {t.name for t in listed}
            for tool in listed:
                assert tool.title == (tool.annotations.title if tool.annotations else None)
                assert "Arguments" not in json.dumps(tool.input_schema), tool.name
                assert "_tool" not in json.dumps(tool.input_schema), tool.name
            result = await client.call_tool("list_accounts", {})
            return tools, bool(result.is_error), str(result.content[0].text)  # type: ignore[union-attr]

    tools, is_error, text = asyncio.run(asyncio.wait_for(go(), TIMEOUT_SECONDS))
    assert tools == READ_TOOLS
    assert is_error and text.startswith("[not_configured] ")
