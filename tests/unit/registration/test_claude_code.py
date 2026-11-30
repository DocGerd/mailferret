from __future__ import annotations

import json
import shlex
from pathlib import Path

import pytest

from mailferret.registration import RegistrationError
from mailferret.registration.claude_code import PluginPresentError, register_claude_code
from mailferret.registration.desktop import launcher_text, register_claude_desktop
from mailferret.registration.launch import Launch, LaunchError, select_launch
from mailferret.registration.runtime import Services
from tests.unit.registration.support import VERSION, fake_claude, posix_only, services, tools_of

pytestmark = posix_only

PLUGIN = json.dumps([{"id": "mailferret@mailferret", "scope": "user", "enabled": True}])


def _s(root: Path, claude: Path | None = None, **overrides: object) -> Services:
    uvx = root / "bin" / "uvx"
    tools = {"uvx": uvx, **({"claude": claude} if claude else {})}
    return services(root, which=tools_of(**tools), **overrides)


def _logged(root: Path) -> list[str]:
    return (root / "claude.log").read_text("utf-8").splitlines()


def test_backup_exists_before_claude_runs_and_entry_is_the_launch(tmp_path: Path) -> None:
    claude = fake_claude(tmp_path)
    scope_file = tmp_path / "home" / ".claude.json"
    scope_file.write_text('{"mcpServers": {"other": {"command": "x"}}}', encoding="utf-8")
    out = register_claude_code(_s(tmp_path, claude), scope="user")
    backups = list(scope_file.parent.glob(".claude.json.*.bak"))
    assert len(backups) == 1
    assert backups[0].stat().st_mode & 0o777 == 0o600
    assert backups[0].read_text("utf-8") == scope_file.read_text("utf-8")
    assert any(line.startswith("Backup: ") for line in out)
    cwd, *argv = _logged(tmp_path)
    assert cwd == str(tmp_path / "project")
    assert argv[:5] == ["mcp", "add-json", "--scope", "user", "mailferret"]
    entry = json.loads(argv[5])
    assert entry["type"] == "stdio"
    assert entry["command"] == str(tmp_path / "bin" / "uvx")
    constraints = tmp_path / "data" / f"constraints-{VERSION}.txt"
    assert entry["args"][entry["args"].index("--constraints") + 1] == str(constraints)
    assert constraints.is_file()


def test_entry_argv_is_the_documented_launch_shared_with_desktop_and_the_script(
    tmp_path: Path,
) -> None:
    claude = fake_claude(tmp_path)
    s = _s(tmp_path, claude)
    register_claude_code(s, scope="user")
    entry = json.loads(_logged(tmp_path)[6])
    argv = [entry["command"], *entry["args"]]
    assert argv == select_launch(s, print_only=False).argv
    assert entry["args"][:3] == ["--no-build", "--python", ">=3.13,<3.16"]
    assert entry["args"][-4:] == ["--from", f"mailferret=={VERSION}", "mailferret", "serve"]
    assert shlex.split(launcher_text(Launch(argv[0], tuple(argv[1:]))).splitlines()[1]) == [
        "exec",
        *argv,
    ]
    desktop = tmp_path / "desktop" / "claude_desktop_config.json"
    register_claude_desktop(s, desktop_config=desktop)
    server = json.loads(desktop.read_text("utf-8"))["mcpServers"]["mailferret"]
    assert [server["command"], *server["args"]] == argv


def test_project_scope_backs_up_the_project_file(tmp_path: Path) -> None:
    claude = fake_claude(tmp_path)
    mcp = tmp_path / "project" / ".mcp.json"
    mcp.write_text("{}", encoding="utf-8")
    register_claude_code(_s(tmp_path, claude), scope="project")
    assert len(list(mcp.parent.glob(".mcp.json.*.bak"))) == 1
    assert "project" in _logged(tmp_path)


def test_no_scope_file_means_no_backup(tmp_path: Path) -> None:
    claude = fake_claude(tmp_path)
    out = register_claude_code(_s(tmp_path, claude), scope="local")
    assert not list((tmp_path / "home").glob("*.bak"))
    assert not any(line.startswith("Backup") for line in out)


def test_claude_failure_is_reported_without_a_traceback(tmp_path: Path) -> None:
    claude = fake_claude(tmp_path, add_exit=1)
    with pytest.raises(RegistrationError, match=r"exit 1.*denied by test"):
        register_claude_code(_s(tmp_path, claude), scope="user")


def test_a_missing_backup_would_make_the_fake_fail(tmp_path: Path) -> None:
    claude = fake_claude(tmp_path)
    (tmp_path / "home" / ".claude.json").write_text("{}", encoding="utf-8")
    result = _s(tmp_path, claude).run(
        [str(claude), "mcp", "add-json", "--scope", "user", "mailferret", "{}"], None
    )
    assert result.returncode == 9


def test_without_the_cli_it_prints_and_writes_nothing(tmp_path: Path) -> None:
    out = register_claude_code(_s(tmp_path), scope="user")
    command = shlex.split(out[-2])
    assert command[:6] == ["claude", "mcp", "add-json", "--scope", "user", "mailferret"]
    assert json.loads(command[6])["args"][2] == ">=3.13,<3.16"
    assert not (tmp_path / "data").exists()


def test_print_writes_nothing_even_with_the_cli(tmp_path: Path) -> None:
    claude = fake_claude(tmp_path)
    register_claude_code(_s(tmp_path, claude), scope="user", print_only=True)
    assert not (tmp_path / "data").exists()
    assert not (tmp_path / "claude.log").exists()


def test_plugin_refuses_without_force_and_names_the_commands(tmp_path: Path) -> None:
    claude = fake_claude(tmp_path, plugins=PLUGIN)
    (tmp_path / "home" / ".claude.json").write_text("{}", encoding="utf-8")
    with pytest.raises(PluginPresentError) as raised:
        register_claude_code(_s(tmp_path, claude), scope="user")
    text = str(raised.value)
    assert "claude plugin disable mailferret@mailferret" in text
    assert "claude plugin uninstall mailferret@mailferret -s user" in text
    assert "--force" in text
    assert not (tmp_path / "claude.log").exists()
    assert not (tmp_path / "data").exists()
    assert not list((tmp_path / "home").glob("*.bak"))


def test_force_registers_and_prints_the_duplicate_and_the_commands(tmp_path: Path) -> None:
    claude = fake_claude(tmp_path, plugins=PLUGIN)
    out = register_claude_code(_s(tmp_path, claude), scope="user", force=True)
    text = "\n".join(out)
    assert "second tool set" in text
    assert "claude plugin uninstall mailferret@mailferret -s user" in text
    assert (tmp_path / "claude.log").is_file()


def test_print_with_the_plugin_installed_shows_the_duplicate_without_refusing(
    tmp_path: Path,
) -> None:
    claude = fake_claude(tmp_path, plugins=PLUGIN)
    out = register_claude_code(_s(tmp_path, claude), scope="user", print_only=True)
    assert "claude plugin disable mailferret@mailferret" in "\n".join(out)


def test_without_the_cli_and_without_a_launcher_it_still_prints(tmp_path: Path) -> None:
    out = register_claude_code(services(tmp_path), scope="user")
    assert "printing the command" in "\n".join(out)
    assert not (tmp_path / "data").exists()


def test_the_server_command_is_announced_before_anything_is_written(tmp_path: Path) -> None:
    claude = fake_claude(tmp_path)
    seen: list[tuple[str, bool, bool]] = []

    def announce(line: str) -> None:
        seen.append((line, (tmp_path / "claude.log").exists(), (tmp_path / "data").exists()))

    register_claude_code(_s(tmp_path, claude), scope="user", announce=announce)
    [(line, ran, wrote)] = seen
    args = json.loads(_logged(tmp_path)[6])["args"]
    assert line == "Server command: " + shlex.join([str(tmp_path / "bin" / "uvx"), *args])
    assert not ran
    assert not wrote


def test_no_launcher_refuses_before_anything_is_written(tmp_path: Path) -> None:
    claude = fake_claude(tmp_path)
    s = services(tmp_path, which=tools_of(claude=claude))
    with pytest.raises(LaunchError):
        register_claude_code(s, scope="user")
    assert not (tmp_path / "data").exists()
    assert not (tmp_path / "claude.log").exists()
