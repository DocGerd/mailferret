from __future__ import annotations

import json
import os
import shlex
import shutil
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest

from mailferret.registration import RegistrationError
from mailferret.registration.claude_code import (
    NotRegisteredError,
    PluginPresentError,
    register_claude_code,
)
from mailferret.registration.desktop import launcher_text, register_claude_desktop
from mailferret.registration.launch import Launch, LaunchError, select_launch
from mailferret.registration.runtime import ProcessError, RunResult, Services
from tests.unit.registration.support import (
    VERSION,
    fake_claude,
    posix_only,
    script,
    services,
    tools_of,
    unprivileged,
)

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


def test_project_scope_takes_no_backup_of_the_project_file(tmp_path: Path) -> None:
    claude = fake_claude(tmp_path)
    mcp = tmp_path / "project" / ".mcp.json"
    mcp.write_text("{}", encoding="utf-8")
    out = register_claude_code(_s(tmp_path, claude), scope="project")
    assert "project" in _logged(tmp_path)
    assert not list(mcp.parent.glob(".mcp.json.*.bak"))
    assert not any(line.startswith("Backup: ") for line in out)


def test_no_scope_file_means_no_backup(tmp_path: Path) -> None:
    claude = fake_claude(tmp_path)
    out = register_claude_code(_s(tmp_path, claude), scope="local")
    assert not list((tmp_path / "home").glob("*.bak"))
    assert not any(line.startswith("Backup") for line in out)


def test_claude_failure_is_reported_without_a_traceback(tmp_path: Path) -> None:
    claude = fake_claude(tmp_path, add_exit=1)
    with pytest.raises(RegistrationError, match=r"exit 1.*denied by test"):
        register_claude_code(_s(tmp_path, claude), scope="user")


def _raising_runner(claude: Path) -> Callable[..., RunResult]:
    def run(argv: Sequence[str], cwd: Path | None) -> RunResult:
        if argv[1:3] == ["mcp", "add-json"]:
            raise ProcessError("claude could not run: TimeoutExpired")
        return RunResult(0, "[]", "")

    return run


def test_a_helper_that_does_not_finish_after_the_backup_names_the_backup(tmp_path: Path) -> None:
    claude = fake_claude(tmp_path)
    scope_file = tmp_path / "home" / ".claude.json"
    scope_file.write_text("{}", encoding="utf-8")
    s = _s(tmp_path, claude, run=_raising_runner(claude))
    with pytest.raises(RegistrationError) as caught:
        register_claude_code(s, scope="user")
    (backup,) = scope_file.parent.glob(".claude.json.*.bak")
    message = str(caught.value)
    assert "did not finish" in message
    assert "may have changed" in message
    assert str(backup) in message
    assert not isinstance(caught.value, ProcessError)


def test_a_helper_that_does_not_finish_without_a_scope_file_names_no_backup(
    tmp_path: Path,
) -> None:
    claude = fake_claude(tmp_path)
    s = _s(tmp_path, claude, run=_raising_runner(claude))
    with pytest.raises(RegistrationError) as caught:
        register_claude_code(s, scope="user")
    assert "did not finish" in str(caught.value)
    assert "backup" not in str(caught.value)


def test_a_missing_backup_would_make_the_fake_fail(tmp_path: Path) -> None:
    claude = fake_claude(tmp_path)
    (tmp_path / "home" / ".claude.json").write_text("{}", encoding="utf-8")
    result = _s(tmp_path, claude).run(
        [str(claude), "mcp", "add-json", "--scope", "user", "mailferret", "{}"], None
    )
    assert result.returncode == 9


def test_without_the_cli_it_explains_exits_and_shows_only_an_absolute_entry(
    tmp_path: Path,
) -> None:
    with pytest.raises(NotRegisteredError, match=r"nothing was registered.*not found") as raised:
        register_claude_code(_s(tmp_path), scope="user")
    command = shlex.split(raised.value.lines[-1])
    assert command[:6] == ["claude", "mcp", "add-json", "--scope", "user", "mailferret"]
    entry = json.loads(command[6])
    assert entry["command"] == str(tmp_path / "bin" / "uvx")
    constraints = Path(entry["args"][entry["args"].index("--constraints") + 1])
    assert constraints.is_file()
    assert not (tmp_path / "claude.log").exists()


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


def test_without_the_cli_and_without_a_launcher_it_refuses_and_prints_nothing(
    tmp_path: Path,
) -> None:
    with pytest.raises(LaunchError):
        register_claude_code(services(tmp_path), scope="user")
    assert not (tmp_path / "data").exists()


def test_print_without_a_launcher_flags_the_entry_as_not_absolute(tmp_path: Path) -> None:
    out = "\n".join(register_claude_code(services(tmp_path), scope="user", print_only=True))
    assert "not an absolute path" in out
    assert "Nothing is registered" in out
    assert not (tmp_path / "data").exists()


def test_print_works_without_the_cli_when_a_launcher_resolves(tmp_path: Path) -> None:
    out = register_claude_code(_s(tmp_path), scope="user", print_only=True)
    assert shlex.split(out[0])[:2] == ["claude", "mcp"]
    assert not any("not an absolute path" in line for line in out)
    assert not (tmp_path / "data").exists()


@posix_only
def test_a_claude_in_the_cwd_is_reported_as_found_but_not_used(tmp_path: Path) -> None:
    planted = fake_claude(tmp_path)
    cwd = planted.parent
    uvx = script(tmp_path / "trusted" / "uvx", "exit 0\n")
    s = services(
        tmp_path,
        cwd=cwd,
        env={"PATH": os.pathsep.join([str(cwd), str(uvx.parent)])},
        which=shutil.which,
    )
    with pytest.raises(NotRegisteredError, match=r"found but not used: found in the current"):
        register_claude_code(s, scope="user", print_only=False)


@posix_only
def test_tools_in_the_home_bin_are_used_when_run_from_home(tmp_path: Path) -> None:
    fake = fake_claude(tmp_path)
    home = tmp_path / "home"
    bin_dir = home / ".local" / "bin"
    bin_dir.mkdir(parents=True)
    shutil.copy(fake, bin_dir / "claude")
    script(bin_dir / "uvx", "exit 0\n")
    s = services(tmp_path, cwd=home, env={"PATH": str(bin_dir)}, which=shutil.which)
    register_claude_code(s, scope="user")
    entry = json.loads(_logged(tmp_path)[6])
    assert entry["command"] == str(bin_dir / "uvx")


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


def test_a_scope_file_that_is_a_directory_is_a_registration_error(tmp_path: Path) -> None:
    claude = fake_claude(tmp_path)
    (tmp_path / "home" / ".claude.json").mkdir()
    with pytest.raises(RegistrationError, match="cannot back up"):
        register_claude_code(_s(tmp_path, claude), scope="user")
    assert not (tmp_path / "claude.log").exists()


@unprivileged
def test_an_unreadable_scope_file_is_a_registration_error(tmp_path: Path) -> None:
    claude = fake_claude(tmp_path)
    scope_file = tmp_path / "home" / ".claude.json"
    scope_file.write_text("{}", encoding="utf-8")
    scope_file.chmod(0)
    try:
        with pytest.raises(RegistrationError, match="cannot back up"):
            register_claude_code(_s(tmp_path, claude), scope="user")
    finally:
        scope_file.chmod(0o600)
    assert scope_file.read_text("utf-8") == "{}"
    assert not (tmp_path / "claude.log").exists()


@unprivileged
def test_an_uninspectable_scope_file_is_a_registration_error(tmp_path: Path) -> None:
    claude = fake_claude(tmp_path)
    s = _s(tmp_path, claude)
    (tmp_path / "home" / ".claude.json").write_text("{}", encoding="utf-8")
    (tmp_path / "home").chmod(0o600)
    try:
        with pytest.raises(RegistrationError, match="cannot inspect"):
            register_claude_code(s, scope="user")
    finally:
        (tmp_path / "home").chmod(0o700)
    assert not (tmp_path / "claude.log").exists()


def test_an_existing_entry_adds_the_remove_hint(tmp_path: Path) -> None:
    claude = fake_claude(
        tmp_path, add_exit=1, add_error="MCP server mailferret already exists in .mcp.json"
    )
    with pytest.raises(RegistrationError, match="already exists") as raised:
        register_claude_code(_s(tmp_path, claude), scope="project")
    assert "claude mcp remove mailferret --scope project" in str(raised.value)
    assert "--force" not in str(raised.value)


def test_another_failure_gets_no_remove_hint(tmp_path: Path) -> None:
    claude = fake_claude(tmp_path, add_exit=1)
    with pytest.raises(RegistrationError) as raised:
        register_claude_code(_s(tmp_path, claude), scope="user")
    assert "claude mcp remove" not in str(raised.value)


def test_success_names_the_next_step(tmp_path: Path) -> None:
    out = register_claude_code(_s(tmp_path, fake_claude(tmp_path)), scope="user")
    assert out[-1] == "Next: restart Claude Code or run /mcp, then run `mailferret doctor`."


def test_a_dangling_symlinked_data_dir_is_refused_and_its_target_not_created(
    tmp_path: Path,
) -> None:
    claude = fake_claude(tmp_path)
    missing = tmp_path / "missing"
    (tmp_path / "link").symlink_to(missing)
    with pytest.raises(RegistrationError, match="dangling symlink"):
        register_claude_code(_s(tmp_path, claude, data_dir=tmp_path / "link"), scope="user")
    assert not missing.exists()
    assert not (tmp_path / "claude.log").exists()
