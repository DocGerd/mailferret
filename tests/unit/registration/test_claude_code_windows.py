from __future__ import annotations

from pathlib import Path

import pytest

from mailferret.registration.claude_code import NotRegisteredError, register_claude_code
from mailferret.registration.runtime import RunResult
from tests.unit.registration.support import VERSION, services, tools_of


def test_a_claude_cmd_is_never_run_and_the_command_is_printed(tmp_path: Path) -> None:
    ran: list[object] = []

    def run(argv: object, cwd: object) -> RunResult:
        ran.append(argv)
        return RunResult(0, "[]", "")

    s = services(
        tmp_path,
        platform="win32",
        which=tools_of(claude=tmp_path / "bin" / "claude.CMD", uvx=tmp_path / "bin" / "uvx.exe"),
        run=run,
    )
    with pytest.raises(NotRegisteredError, match=r"not an \.exe") as raised:
        register_claude_code(s, scope="user")
    assert ran == []
    text = "\n".join(raised.value.lines)
    assert "claude mcp add-json" in text
    assert "POSIX shells" in text
    assert f"mailferret=={VERSION}" in text
