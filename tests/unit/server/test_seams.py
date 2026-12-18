from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from mcp import Client
from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult

from mailferret.config import Config
from mailferret.server.app import INSTRUCTIONS, TOOL_NAMES, ServerParts, build_server
from mailferret.server.outputs import AccountList
from mailferret.server.runtime import build_runtime


def runtime(tmp_path: Path) -> Any:
    return build_runtime(Config.model_validate({}), data_dir=tmp_path / "data")


def fake_tool(name: str, seen: list[ServerParts]) -> Any:
    def register(parts: ServerParts) -> None:
        seen.append(parts)

        @parts.tool(
            name,
            "Fake",
            read_only=False,
            destructive=True,
            idempotent=False,
            open_world=False,
            meta={"k": "v"},
        )
        async def fake() -> CallToolResult:
            runtime = await parts.active()
            end = parts.call_end(asyncio.get_running_loop().time(), runtime.limits)
            deadline = parts.left(end)
            return await parts.build(
                None, lambda: parts.built(AccountList(accounts=[]), runtime.limits, deadline)
            )

    return register


def listed(server: MCPServer) -> list[str]:
    async def go() -> list[str]:
        async with Client(server) as client:
            return [t.name for t in (await client.list_tools()).tools]

    return asyncio.run(go())


def call(server: MCPServer, name: str) -> CallToolResult:
    async def go() -> CallToolResult:
        async with Client(server) as client:
            return await client.call_tool(name, {})

    return asyncio.run(go())


def test_default_server_is_the_read_server(tmp_path: Path) -> None:
    server = build_server(runtime(tmp_path))
    assert listed(server) == list(TOOL_NAMES)
    assert server.instructions == INSTRUCTIONS
    text = str(call(server, "nope").content[0].text)  # type: ignore[attr-defined]
    assert text.endswith("unknown tool; available: " + ", ".join(TOOL_NAMES))


def test_extra_tool_listed_after_read_tools_and_callable(tmp_path: Path) -> None:
    seen: list[ServerParts] = []
    server = build_server(runtime(tmp_path), register=[fake_tool("fake_one", seen)])
    assert listed(server) == [*TOOL_NAMES, "fake_one"]
    assert not call(server, "fake_one").is_error
    assert seen[0].deadline_text == "the tool deadline passed"
    text = str(call(server, "nope").content[0].text)  # type: ignore[attr-defined]
    assert ", ".join([*TOOL_NAMES, "fake_one"]) in text


def test_instructions_overridden_per_instance(tmp_path: Path) -> None:
    custom = build_server(runtime(tmp_path), instructions="custom")
    other = build_server(runtime(tmp_path))
    assert custom.instructions == "custom"
    assert other.instructions == INSTRUCTIONS


def test_servers_do_not_share_extras(tmp_path: Path) -> None:
    first = build_server(runtime(tmp_path), register=[fake_tool("one", [])])
    second = build_server(runtime(tmp_path), register=[fake_tool("two", [])])
    plain = build_server(runtime(tmp_path))
    assert listed(first)[-1] == "one"
    assert listed(second)[-1] == "two"
    assert listed(plain) == list(TOOL_NAMES)
    assert "two" not in str(call(first, "two").content[0].text)  # type: ignore[attr-defined]


def test_extra_tool_annotations_and_meta_are_listed(tmp_path: Path) -> None:
    server = build_server(runtime(tmp_path), register=[fake_tool("fake_one", [])])

    async def go() -> Any:
        async with Client(server) as client:
            return next(t for t in (await client.list_tools()).tools if t.name == "fake_one")

    tool = asyncio.run(go())
    hints = tool.annotations
    assert (
        hints.read_only_hint,
        hints.destructive_hint,
        hints.idempotent_hint,
        hints.open_world_hint,
    ) == (False, True, False, False)
    assert (tool.meta or {}).get("k") == "v"
    assert not call(server, "fake_one").is_error


def test_duplicate_tool_name_refused(tmp_path: Path) -> None:
    for name in (TOOL_NAMES[0], "dup"):
        with pytest.raises(ValueError, match="already registered"):
            build_server(runtime(tmp_path), register=[fake_tool("dup", []), fake_tool(name, [])])
