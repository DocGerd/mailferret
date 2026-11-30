from __future__ import annotations

import json
import shlex
from pathlib import Path

from click.testing import CliRunner

from mailferret.cli import main
from tests.unit.registration.support import fake_claude, posix_only, services, tools_of


def _invoke(root: Path, *args: str, claude: Path | None = None) -> tuple[int, str]:
    tools = {"uvx": root / "bin" / "uvx", **({"claude": claude} if claude else {})}
    s = services(root, which=tools_of(**tools))
    result = CliRunner().invoke(main, ["register", *args], obj=s)
    return result.exit_code, result.output


@posix_only
def test_claude_code_registers_through_the_cli(tmp_path: Path) -> None:
    claude = fake_claude(tmp_path)
    code, output = _invoke(tmp_path, "claude-code", "--scope", "project", claude=claude)
    assert code == 0
    assert "Registered" in output
    assert "project" in (tmp_path / "claude.log").read_text("utf-8").splitlines()


@posix_only
def test_plugin_refusal_is_a_clean_error_and_force_overrides(tmp_path: Path) -> None:
    plugin = json.dumps([{"id": "mailferret@mailferret", "scope": "user", "enabled": True}])
    claude = fake_claude(tmp_path, plugins=plugin)
    code, output = _invoke(tmp_path, "claude-code", claude=claude)
    assert code != 0
    assert "claude plugin uninstall mailferret@mailferret -s user" in output
    assert "Traceback" not in output
    code, output = _invoke(tmp_path, "claude-code", "--force", claude=claude)
    assert code == 0


def test_print_shows_the_command(tmp_path: Path) -> None:
    code, output = _invoke(tmp_path, "claude-code", "--print")
    assert code == 0
    assert shlex.split(output.splitlines()[-2])[:4] == ["claude", "mcp", "add-json", "--scope"]
    assert not (tmp_path / "data").exists()


def test_desktop_print(tmp_path: Path) -> None:
    code, output = _invoke(tmp_path, "claude-desktop", "--print", "--desktop-config", "c.json")
    assert code == 0
    assert '"mcpServers"' in output


def test_without_the_cli_the_command_is_shown_and_the_exit_is_nonzero(tmp_path: Path) -> None:
    code, output = _invoke(tmp_path, "claude-code")
    assert code != 0
    assert "nothing was registered" in output
    assert "mcp add-json" in output
    assert (tmp_path / "data").is_dir()
