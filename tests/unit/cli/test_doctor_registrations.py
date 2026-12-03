"""`doctor` registrations (A§9.5, A§9.6, T-11, T-12): every visible entry, read-only."""

from __future__ import annotations

import importlib
import json
import os
import shlex
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from click.testing import Result

from mailferret.cli import main
from mailferret.cli.context import Deps
from mailferret.cli.doctor_report import Report
from mailferret.limits import DOCTOR_FILE_MAX_BYTES, DOCTOR_SCRIPT_MAX_BYTES
from mailferret.registration import Candidate
from mailferret.registration.plugin import PluginInstall
from tests.unit.cli.conftest import Env
from tests.unit.cli.test_doctor import DoctorEnv, _no_process, snapshot
from tests.unit.registration.support import posix_only, script, services

registrations = importlib.import_module("mailferret.cli.doctor_registrations")
Found = registrations.Found
WSL_EXE = "C:\\Windows\\System32\\wsl.exe"


@pytest.fixture
def root(env: Env) -> Path:
    env.config.write_text("schema_version = 1\n", encoding="utf-8")
    services(env.config.parent)
    return env.config.parent


def run(env: Env, root: Path, *args: str, environ: dict[str, str] | None = None) -> Result:
    s = services(root, run=_no_process, env=environ or {})
    obj = DoctorEnv(Deps(env.data_dir, lambda *_: env.backend), s)
    return env.runner.invoke(
        main, ["doctor", *args, "--config", str(env.config)], obj=obj, catch_exceptions=False
    )


def _launchers(root: Path) -> tuple[Path, Path]:
    uvx = script(root / "tools" / "uvx", "exit 0\n")
    constraints = root / "data" / "constraints.txt"
    constraints.parent.mkdir(exist_ok=True)
    constraints.write_text("x==1\n", encoding="utf-8")
    return uvx, constraints


def _entry(uvx: Path | str, constraints: Path | str) -> dict[str, Any]:
    return {
        "type": "stdio",
        "command": str(uvx),
        "args": ["--no-build", "--constraints", str(constraints), "--from", "mailferret==1", "x"],
    }


def _user_file(root: Path, entry: dict[str, Any], projects: dict[str, Any] | None = None) -> Path:
    path = root / "home" / ".claude.json"
    path.write_text(
        json.dumps({"mcpServers": {"mailferret": entry}, "projects": projects or {}}),
        encoding="utf-8",
    )
    return path


def _plugin_record(root: Path) -> None:
    record = root / "home" / ".claude" / "plugins" / "installed_plugins.json"
    record.parent.mkdir(parents=True)
    record.write_text(
        json.dumps({"plugins": {"mailferret@mailferret": [{"scope": "user", "enabled": True}]}}),
        encoding="utf-8",
    )


def test_without_a_registration_doctor_says_so(env: Env, root: Path) -> None:
    result = run(env, root)
    assert result.exit_code == 0
    assert "no mailferret registration was found" in result.output


@posix_only
def test_a_good_user_scope_entry_has_its_launcher_and_constraints_checked(
    env: Env, root: Path
) -> None:
    uvx, constraints = _launchers(root)
    _user_file(root, _entry(uvx, constraints))
    result = run(env, root)
    assert result.exit_code == 0, result.output
    assert f"launcher {uvx}" in result.output
    assert f"constraints file {constraints}" in result.output


@posix_only
def test_a_missing_launcher_or_constraints_file_is_a_failure(env: Env, root: Path) -> None:
    uvx, constraints = _launchers(root)
    _user_file(root, _entry(root / "tools" / "gone", root / "data" / "gone.txt"))
    result = run(env, root)
    assert result.exit_code != 0
    assert "gone does not exist" in result.output
    assert "gone.txt does not exist" in result.output
    assert str(uvx) not in result.output
    assert constraints.exists()


@posix_only
def test_a_launcher_that_is_not_executable_fails(env: Env, root: Path) -> None:
    uvx, constraints = _launchers(root)
    uvx.chmod(0o600)
    _user_file(root, _entry(uvx, constraints))
    result = run(env, root)
    assert result.exit_code != 0
    assert "is not executable" in result.output


def test_a_bare_launcher_is_a_warning_not_a_failure(env: Env, root: Path) -> None:
    _user_file(root, {"command": "uvx", "args": ["serve"]})
    result = run(env, root)
    assert result.exit_code == 0
    assert "launcher uvx is not an absolute path" in result.output


@posix_only
def test_project_local_and_user_scope_entries_are_all_listed(env: Env, root: Path) -> None:
    uvx, constraints = _launchers(root)
    entry = _entry(uvx, constraints)
    here = {"mcpServers": {"mailferret": entry}}
    _user_file(root, entry, {"/work/app": here, str(root / "project"): here})
    (root / "project" / ".mcp.json").write_text(
        json.dumps({"mcpServers": {"mailferret": entry}}), encoding="utf-8"
    )
    result = run(env, root)
    assert "Claude Code user scope" in result.output
    assert "Claude Code local scope, project /work/app" in result.output
    assert "Claude Code project scope" in result.output
    assert "registered in 3 Claude Code scopes here" in result.output
    assert "run it in /work/app" not in result.output


@posix_only
def test_a_manual_entry_beside_the_plugin_is_reported_as_a_duplicate(env: Env, root: Path) -> None:
    uvx, constraints = _launchers(root)
    _user_file(root, _entry(uvx, constraints))
    _plugin_record(root)
    result = run(env, root)
    assert "plugin mailferret@mailferret scope=user" in result.output
    assert "duplicates the installed plugin" in result.output
    assert "claude mcp remove mailferret -s user" in result.output


def test_an_entry_in_the_plugins_form_is_reported_as_a_duplicate_without_a_guess(
    env: Env, root: Path
) -> None:
    _user_file(root, _entry("uvx", "/p/constraints.txt"))
    _plugin_record(root)
    result = run(env, root)
    assert "duplicates the installed plugin" in result.output
    assert "if its command and args are exactly the plugin's" in result.output
    assert "suppresses the plugin server and" in result.output


def test_an_entry_never_shows_its_env_values(env: Env, root: Path) -> None:
    _user_file(root, {"command": "uvx", "args": [], "env": {"EXTRA_VAR": "env-canary-value"}})
    result = run(env, root)
    assert "sets env (EXTRA_VAR)" in result.output
    assert "env-canary-value" not in result.output


def test_a_malformed_entry_fails(env: Env, root: Path) -> None:
    _user_file(root, {"command": 1})
    assert run(env, root).exit_code != 0


def test_a_broken_registration_file_is_a_warning(env: Env, root: Path) -> None:
    (root / "home" / ".claude.json").write_text("{not json", encoding="utf-8")
    result = run(env, root)
    assert "is not valid JSON" in result.output
    assert result.exit_code == 0


def test_an_msix_install_asks_for_its_config_path(env: Env, root: Path) -> None:
    package = root / "mnt" / "c" / "Users" / "u" / "AppData" / "Local" / "Packages" / "Claude_x"
    package.mkdir(parents=True)
    result = run(env, root, environ={"WSL_DISTRO_NAME": "d"})
    assert "MSIX install" in result.output
    assert "[WARN] Claude Desktop MSIX" not in result.output
    assert "[info] Claude Desktop MSIX install" in result.output
    assert "--desktop-config" in result.output
    assert result.exit_code == 0


def _desktop(
    root: Path, *, script_path: Path, user: str = "tester", command: str = WSL_EXE
) -> Path:
    config = root / "mnt" / "c" / "Users" / "u" / "AppData" / "Roaming" / "Claude"
    config.mkdir(parents=True)
    path = config / "claude_desktop_config.json"
    entry = {
        "command": command,
        "args": ["-d", "d", "-u", user, "--exec", str(script_path)],
    }
    path.write_text(json.dumps({"mcpServers": {"mailferret": entry}}), encoding="utf-8")
    return path


def _launcher_script(root: Path, uvx: Path, constraints: Path) -> Path:
    directory = root / "data"
    directory.mkdir(exist_ok=True)
    directory.chmod(0o700)
    path = directory / "launch-claude-desktop.sh"
    path.write_text(
        f"#!/bin/sh\nexec {shlex.join([str(uvx), '--constraints', str(constraints), 'x'])}\n",
        encoding="utf-8",
    )
    path.chmod(0o700)
    return path


@pytest.fixture
def wsl_script(root: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    uvx, constraints = _launchers(root)
    path = _launcher_script(root, uvx, constraints)
    _desktop(root, script_path=path)
    monkeypatch.setattr(registrations, "uid_of", lambda _user: os.geteuid())
    return path


def _wsl(env: Env, root: Path) -> Result:
    return run(env, root, environ={"WSL_DISTRO_NAME": "d"})


@posix_only
def test_a_wsl_desktop_entry_has_its_script_and_the_launcher_it_execs_checked(
    env: Env, root: Path, wsl_script: Path
) -> None:
    result = _wsl(env, root)
    assert result.exit_code == 0, result.output
    assert f"launcher script {wsl_script}" in result.output
    assert "script: launcher" in result.output
    assert "script: constraints file" in result.output
    assert "(T-11)" not in result.output


@posix_only
def test_t11_a_script_owned_by_another_user_is_warned(
    env: Env, root: Path, wsl_script: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(registrations, "uid_of", lambda _user: os.geteuid() + 1)
    result = _wsl(env, root)
    assert "owned by another user than tester" in result.output


@posix_only
def test_t11_a_group_writable_script_is_warned(env: Env, root: Path, wsl_script: Path) -> None:
    wsl_script.chmod(0o770)
    assert "launcher script is writable by group or others" in _wsl(env, root).output


@posix_only
def test_t11_a_group_writable_parent_directory_is_warned(
    env: Env, root: Path, wsl_script: Path
) -> None:
    wsl_script.parent.chmod(0o770)
    try:
        result = _wsl(env, root)
    finally:
        wsl_script.parent.chmod(0o700)
    assert "launcher script's directory: data is writable by group or others" in result.output


@posix_only
def test_a_wsl_script_that_is_missing_or_a_symlink_fails(
    env: Env, root: Path, wsl_script: Path
) -> None:
    target = wsl_script.with_name("real.sh")
    wsl_script.rename(target)
    assert "does not exist" in _wsl(env, root).output
    wsl_script.symlink_to(target)
    result = _wsl(env, root)
    assert result.exit_code != 0
    assert "not a regular file" in result.output


@posix_only
def test_a_wsl_script_whose_launcher_is_gone_fails(env: Env, root: Path, wsl_script: Path) -> None:
    (root / "tools" / "uvx").unlink()
    result = _wsl(env, root)
    assert result.exit_code != 0
    assert "script: launcher" in result.output
    assert "does not exist" in result.output


@posix_only
def test_a_wsl_script_with_other_content_is_warned(env: Env, root: Path, wsl_script: Path) -> None:
    wsl_script.write_text("#!/bin/sh\necho hi\nexec x\n", encoding="utf-8")
    wsl_script.chmod(0o700)
    assert "not `#!/bin/sh` and one `exec` line" in _wsl(env, root).output


@posix_only
def test_a_script_exec_line_with_spaces_and_metacharacters_is_read_back(
    env: Env, root: Path, wsl_script: Path
) -> None:
    uvx = script(root / "to ols" / "uv;x", "exit 0\n")
    constraints = root / "data" / "c o;n.txt"
    constraints.write_text("x\n", encoding="utf-8")
    _launcher_script(root, uvx, constraints)
    result = _wsl(env, root)
    assert result.exit_code == 0, result.output
    assert f"launcher {uvx}" in result.output
    assert f"constraints file {constraints}" in result.output


@posix_only
def test_t12_doctor_writes_nothing_and_leaves_no_backup(
    env: Env, root: Path, wsl_script: Path
) -> None:
    _user_file(root, _entry("uvx", "/p/constraints.txt"))
    before = snapshot(root)
    modes = {p: p.stat().st_mode for p in root.rglob("*")}
    _wsl(env, root)
    assert snapshot(root) == before
    assert {p: p.stat().st_mode for p in root.rglob("*")} == modes
    assert not list(root.rglob("*.bak"))


@posix_only
def test_desktop_config_option_checks_a_given_file(env: Env, root: Path) -> None:
    path = root / "desktop.json"
    path.write_text(
        json.dumps({"mcpServers": {"mailferret": {"command": "/nowhere/uvx", "args": []}}}),
        encoding="utf-8",
    )
    result = run(env, root, "--desktop-config", str(path))
    assert result.exit_code != 0
    assert "/nowhere/uvx does not exist" in result.output


def test_a_windows_launcher_is_not_checked_from_another_platform(env: Env, root: Path) -> None:
    path = root / "desktop.json"
    entry = {"command": "C:\\Tools\\uvx.exe", "args": []}
    path.write_text(json.dumps({"mcpServers": {"mailferret": entry}}), encoding="utf-8")
    result = run(env, root, "--desktop-config", str(path))
    assert result.exit_code == 0
    assert "is a Windows path; not checked from here" in result.output


@posix_only
def test_a_fifo_as_a_registration_file_is_not_opened_for_reading(env: Env, root: Path) -> None:
    os.mkfifo(root / "project" / ".mcp.json")
    result = run(env, root)
    assert "is not a regular file" in result.output


@posix_only
def test_a_fifo_in_place_of_the_launcher_script_is_not_read(root: Path) -> None:
    fifo = root / "script.sh"
    os.mkfifo(fifo)
    writer = os.open(fifo, os.O_RDWR)
    try:
        os.write(writer, b"#!/bin/sh\nexec /bin/sh\n")
        report = Report()
        registrations._check_script_body(services(root), report, "entry", fifo)
    finally:
        os.close(writer)
    assert [level for level, _ in report.entries] == ["warn"]


@pytest.fixture
def reads(monkeypatch: pytest.MonkeyPatch) -> list[tuple[int, int]]:
    """(limit asked, bytes returned) of each bounded read."""
    seen: list[tuple[int, int]] = []
    real = registrations._read_regular

    def spy(path: Path, limit: int) -> bytes:
        raw: bytes = real(path, limit)
        seen.append((limit, len(raw)))
        return raw

    monkeypatch.setattr(registrations, "_read_regular", spy)
    return seen


def _padded(head: bytes, size: int, tail: bytes = b"") -> bytes:
    return head + b" " * (size - len(head) - len(tail)) + tail


@pytest.mark.parametrize("size", [DOCTOR_FILE_MAX_BYTES, DOCTOR_FILE_MAX_BYTES + 1])
def test_l42_a_registration_file_is_read_up_to_the_cap_and_refused_past_it(
    env: Env, root: Path, size: int, reads: list[tuple[int, int]]
) -> None:
    head = json.dumps({"mcpServers": {"mailferret": {"command": "uvx", "args": []}}}).encode()
    (root / "project" / ".mcp.json").write_bytes(_padded(head, size))
    result = run(env, root)
    assert (DOCTOR_FILE_MAX_BYTES + 1, size) in reads
    too_large = "is too large to read" in result.output
    assert too_large == (size > DOCTOR_FILE_MAX_BYTES)
    assert ("launcher uvx is not an absolute path" in result.output) == (not too_large)


@posix_only
@pytest.mark.parametrize("size", [DOCTOR_SCRIPT_MAX_BYTES, DOCTOR_SCRIPT_MAX_BYTES + 1])
def test_l43_a_launcher_script_is_read_up_to_the_cap_and_refused_past_it(
    root: Path, size: int, reads: list[tuple[int, int]]
) -> None:
    script_path = root / "script.sh"
    script_path.write_bytes(_padded(b"#!/bin/sh\nexec /bin/sh", size, b"\n"))
    report = Report()
    registrations._check_script_body(services(root), report, "entry", script_path)
    assert reads == [(DOCTOR_SCRIPT_MAX_BYTES + 1, size)]
    levels = [level for level, _ in report.entries]
    assert levels == (["warn"] if size > DOCTOR_SCRIPT_MAX_BYTES else ["ok"])


def test_l42_l43_a_file_far_past_the_cap_is_read_only_one_byte_past_it(
    root: Path, reads: list[tuple[int, int]]
) -> None:
    big = root / "big"
    big.write_bytes(b" " * (DOCTOR_SCRIPT_MAX_BYTES + 100))
    registrations._check_script_body(services(root), Report(), "entry", big)
    assert reads == [(DOCTOR_SCRIPT_MAX_BYTES + 1, DOCTOR_SCRIPT_MAX_BYTES + 1)]


def _entries(report: Report, level: str) -> list[str]:
    return [text for lvl, text in report.entries if lvl == level]


def test_the_plugin_ids_are_printable_cut_and_listed_once(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid = "mailferret@evil\x1b[31m" + "x" * 200
    other = "mailferret@a"
    installs = [
        PluginInstall(pid, "user"),
        PluginInstall(pid, "project", "/p/\x1b[0m"),
        PluginInstall(other, "user"),
    ]
    seen: list[tuple[str | None, object]] = []

    def detect(claude: str | None, s: object) -> list[PluginInstall]:
        seen.append((claude, s))
        return installs

    monkeypatch.setattr(registrations, "detect_plugins", detect)
    report = Report()
    manual = Found("manual", "user", {})
    s = services(root)
    registrations.check_registrations(s, report, ())
    assert len(seen) == 1
    registrations._check_duplicates(report, installs, [manual], root)
    info = _entries(report, "info")
    assert all("\x1b" not in text for text in info)
    assert any("?[31m" in text and "(cut, " in text for text in info)
    (warning,) = _entries(report, "warn")
    ids = warning.split("(", 1)[1].split("): ", 1)[0]
    assert "\x1b" not in warning
    assert ids.count("mailferret@a") == 1
    assert "(cut, " in ids
    assert ids.count("evil") == 1


@pytest.mark.parametrize(
    ("where", "expected"),
    [
        ("", "`claude mcp remove mailferret -s local`"),
        ("/p q/x", "`claude mcp remove mailferret -s local` (run it in '/p q/x')"),
        ("/p/\x1b[0m", "(run it in '/p/?[0m')"),
    ],
)
def test_the_remove_hint_names_where_to_run_it(where: str, expected: str) -> None:
    hint = registrations._remove_hint(Found("l", "local", {}, where))
    assert hint.startswith("`claude mcp remove mailferret -s local`")
    assert expected in hint
    assert ("run it in" in hint) == bool(where)


def test_a_long_remove_hint_location_is_cut() -> None:
    hint = registrations._remove_hint(Found("l", "local", {}, "/" + "d" * 300))
    assert "(cut, " in hint
    assert "d" * 300 not in hint


def test_the_msix_path_is_escaped_but_never_cut(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    package = root / ("Claude_" + "p" * 200 + "\x1b[31m")
    asked: list[str] = []

    def candidates(
        platform: str, env: Mapping[str, str], home: Path, *, wsl_mount: Path
    ) -> list[Candidate]:
        asked.append(platform)
        return [Candidate(package, "msix")]

    monkeypatch.setattr(registrations, "desktop_candidates", candidates)
    report = Report()
    registrations._desktop(services(root), report, ())
    assert asked
    assert not _entries(report, "warn")
    (text,) = _entries(report, "info")
    assert text.endswith("p" * 200 + "?[31m")
    assert "(cut, " not in text
    assert "\x1b" not in text


def test_a_plugin_id_installed_several_times_is_named_once(root: Path) -> None:
    installs = [
        PluginInstall("mailferret@a", "user"),
        PluginInstall("mailferret@a", "project"),
        PluginInstall("mailferret@a", "local"),
        PluginInstall("mailferret@b", "user"),
    ]
    report = Report()
    registrations._check_duplicates(report, installs, [Found("manual", "user", {})], root)
    (warning,) = _entries(report, "warn")
    assert "(mailferret@a, mailferret@b)" in warning
