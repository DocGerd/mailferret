from __future__ import annotations

import json
import shlex
from pathlib import Path

import pytest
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


@pytest.mark.parametrize(
    "args",
    [["claude-code", "--print"], ["claude-desktop", "--print", "--desktop-config", "c.json"]],
)
def test_a_missing_config_from_the_environment_is_an_error(tmp_path: Path, args: list[str]) -> None:
    missing = tmp_path / "gone.toml"
    s = services(
        tmp_path,
        which=tools_of(uvx=tmp_path / "bin" / "uvx"),
        env={"MAILFERRET_CONFIG": str(missing)},
    )
    result = CliRunner().invoke(main, ["register", *args], obj=s)
    assert result.exit_code != 0
    assert str(missing) in result.output
    assert "MAILFERRET_CONFIG" in result.output
    assert "--config" not in result.output
    assert "mailferret setup" in result.output


def test_an_existing_config_from_the_environment_is_accepted(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text("schema_version = 1\n", encoding="utf-8")
    s = services(
        tmp_path,
        which=tools_of(uvx=tmp_path / "bin" / "uvx"),
        env={"MAILFERRET_CONFIG": str(config)},
    )
    result = CliRunner().invoke(main, ["register", "claude-code", "--print"], obj=s)
    assert result.exit_code == 0, result.output


def test_each_force_option_has_its_own_help() -> None:
    def force_help(*path: str) -> str:
        output = CliRunner().invoke(main, [*path, "--help"]).output
        return " ".join(output.split("--force", 1)[1].split("--")[0].split())

    code = force_help("register", "claude-code")
    desktop = force_help("register", "claude-desktop")
    assert code != desktop
    assert "plugin" in code
    assert "Replace" in desktop


def test_summaries_are_not_cut_mid_word() -> None:
    top = CliRunner().invoke(main, ["--help"]).output
    sub = CliRunner().invoke(main, ["register", "--help"]).output
    flat = " ".join(top.split())
    assert "doctor Check config, credentials and registrations." in flat
    assert "setup Add an account and test it read-only." in flat
    flat_sub = " ".join(sub.split())
    assert "claude-code Add mailferret to Claude Code." in flat_sub
    assert "claude-desktop Add mailferret to Claude Desktop." in flat_sub


def test_a_control_character_in_the_config_path_is_not_echoed(tmp_path: Path) -> None:
    hostile = str(tmp_path / "x\x1b]0;pwned\x07y.toml")
    s = services(tmp_path, which=tools_of(), env={"MAILFERRET_CONFIG": hostile})
    result = CliRunner().invoke(main, ["register", "claude-code", "--print"], obj=s)
    assert result.exit_code != 0
    assert "\x1b" not in result.output and "\x07" not in result.output
    assert "x?]0;pwned?y.toml" in result.output
