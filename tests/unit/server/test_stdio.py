"""``mailferret serve`` over a real stdio pipe, with no config (A§2.3, T-20)."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

from mcp import Client, StdioServerParameters

from tests.unit.server.test_tools import READ_TOOLS

TIMEOUT_SECONDS = 30
NO_ACCOUNTS_LINE = (
    "no accounts configured; run `uvx mailferret setup` (`mailferret setup` if installed as a tool)"
)


def _empty_config(tmp_path: Path) -> Path:
    path = tmp_path / "config.toml"
    path.write_text("schema_version = 1\n", encoding="utf-8")
    return path


def test_serve_lists_the_read_tools_and_answers_not_configured(tmp_path: Path) -> None:
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "mailferret", "serve"],
        env={**os.environ, "MAILFERRET_CONFIG": str(_empty_config(tmp_path))},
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


def _frame(message: dict[str, object]) -> bytes:
    return json.dumps({"jsonrpc": "2.0", **message}).encode() + b"\n"


def _initialize_frames() -> list[bytes]:
    initialize = {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "raw-pipe", "version": "0"},
    }
    return [
        _frame({"id": 1, "method": "initialize", "params": initialize}),
        _frame({"method": "notifications/initialized"}),
        _frame({"id": 2, "method": "tools/list"}),
    ]


def _serve_raw(tmp_path: Path) -> tuple[list[bytes], bytes]:
    requests = _initialize_frames()
    proc = subprocess.Popen(
        [sys.executable, "-m", "mailferret", "serve"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env={**os.environ, "MAILFERRET_CONFIG": str(_empty_config(tmp_path))},
    )
    assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
    timer = threading.Timer(TIMEOUT_SECONDS, proc.kill)
    timer.start()
    try:
        for request in requests:
            proc.stdin.write(request)
        proc.stdin.flush()
        lines: list[bytes] = []
        answered: set[object] = set()
        while answered < {1, 2}:
            line = proc.stdout.readline()
            assert line, "server closed stdout before answering"
            lines.append(line)
            frame = json.loads(line)
            if isinstance(frame, dict) and "result" in frame:
                answered.add(frame.get("id"))
        proc.stdin.close()
        lines.extend(proc.stdout.read().splitlines(keepends=True))
        errors = proc.stderr.read()
        assert proc.wait(timeout=TIMEOUT_SECONDS) == 0
    finally:
        timer.cancel()
        proc.kill()
        proc.stdout.close()
        proc.stderr.close()
        proc.wait()
    return lines, errors


def test_every_stdout_line_is_a_json_rpc_frame(tmp_path: Path) -> None:
    lines, _ = _serve_raw(tmp_path)
    for line in lines:
        frame = json.loads(line)
        assert isinstance(frame, dict) and frame["jsonrpc"] == "2.0", line
    listing = next(f for f in map(json.loads, lines) if f.get("id") == 2)
    assert {t["name"] for t in listing["result"]["tools"]} == READ_TOOLS


def test_no_accounts_is_noted_once_on_stderr_and_stdout_stays_clean(tmp_path: Path) -> None:
    lines, errors = _serve_raw(tmp_path)
    assert errors.decode().count(NO_ACCOUNTS_LINE) == 1
    assert NO_ACCOUNTS_LINE.encode() not in b"".join(lines)
