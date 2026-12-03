from __future__ import annotations

import json
import os
import shlex
import shutil
import stat
import subprocess
from pathlib import Path
from typing import Any

import pytest

from mailferret.registration import RegistrationError
from mailferret.registration.desktop import (
    LAUNCHER_NAME,
    UnsafeArgumentError,
    launcher_text,
    register_claude_desktop,
    write_launcher,
)
from mailferret.registration.launch import Launch, select_launch
from mailferret.registration.runtime import Services
from tests.unit.registration.support import (
    VERSION,
    fifo_refused,
    posix_only,
    script,
    services,
    tools_of,
    unprivileged,
)

WSL_EXE = "C:\\Windows\\System32\\wsl.exe"
ENV = {"WSL_DISTRO_NAME": "Distro"}


def _wsl(root: Path, data: str = "data", uvx: str = "bin/uvx", **extra: Any) -> Services:
    (root / "mnt" / "c" / "Windows" / "System32").mkdir(parents=True)
    (root / "mnt" / "c" / "Windows" / "System32" / "wsl.exe").write_text("")
    config = root / "mnt" / "c" / "Users" / "u1" / "AppData" / "Roaming" / "Claude"
    config.mkdir(parents=True)
    (config / "claude_desktop_config.json").write_text(
        json.dumps({"theme": 1, "mcpServers": {"other": {"command": "x"}}}), encoding="utf-8"
    )
    wslpath = script(root / "bin" / "wslpath", f"printf '%s\\n' '{WSL_EXE}'\n")
    return services(
        root,
        data_dir=root / data,
        which=tools_of(uvx=root / uvx, wslpath=wslpath),
        **{"env": ENV, **extra},
    )


def _fresh_config(root: Path) -> None:
    _config(root).write_text(json.dumps({"mcpServers": {}}), encoding="utf-8")


def _config(root: Path) -> Path:
    return (
        root / "mnt" / "c" / "Users" / "u1" / "AppData" / "Roaming" / "Claude"
    ) / "claude_desktop_config.json"


def _server(root: Path) -> dict[str, Any]:
    servers: dict[str, Any] = json.loads(_config(root).read_text("utf-8"))["mcpServers"]
    return servers


@posix_only
def test_wsl_entry_runs_wsl_exe_with_the_launcher_script(tmp_path: Path) -> None:
    s = _wsl(tmp_path)
    register_claude_desktop(s)
    launcher = tmp_path / "data" / LAUNCHER_NAME
    servers = _server(tmp_path)
    assert servers["mailferret"] == {
        "command": WSL_EXE,
        "args": ["-d", "Distro", "-u", "tester", "--exec", str(launcher)],
    }
    assert servers["other"] == {"command": "x"}
    assert json.loads(_config(tmp_path).read_text("utf-8"))["theme"] == 1
    assert len(list(_config(tmp_path).parent.glob("*.bak"))) == 1


@posix_only
def test_launcher_script_has_one_exec_line_owner_and_mode(tmp_path: Path) -> None:
    s = _wsl(tmp_path)
    register_claude_desktop(s)
    launcher = tmp_path / "data" / LAUNCHER_NAME
    lines = launcher.read_text("utf-8").splitlines()
    assert lines[0] == "#!/bin/sh"
    assert len(lines) == 2
    argv = shlex.split(lines[1])
    assert argv[0] == "exec"
    assert argv[1:] == [
        str(tmp_path / "bin" / "uvx"),
        "--no-build",
        "--python",
        ">=3.13,<3.16",
        "--constraints",
        str(tmp_path / "data" / f"constraints-{VERSION}.txt"),
        "--from",
        f"mailferret=={VERSION}",
        "mailferret",
        "serve",
    ]
    info = launcher.stat()
    assert info.st_uid == os.geteuid()
    assert stat.S_IMODE(info.st_mode) == 0o700
    assert stat.S_IMODE(launcher.parent.stat().st_mode) == 0o700


@posix_only
def test_exec_line_survives_a_space_and_shell_metacharacters(tmp_path: Path) -> None:
    uvx = script(tmp_path / "my bin;$(touch pwned)" / "uvx", 'printf "%s\\n" "$@"\n')
    constraints = tmp_path / "con straints;`x`&" / "c.txt"
    launch = Launch(str(uvx), ("--constraints", str(constraints), "--from", "a b"), constraints)
    text = launcher_text(launch)
    assert text.count("\n") == 2
    assert shlex.split(text.splitlines()[1])[1:] == launch.argv
    launcher = script(tmp_path / "launch.sh", "")
    launcher.write_text(text, encoding="utf-8")
    ran = subprocess.run(  # noqa: S603
        ["/bin/sh", str(launcher)],
        timeout=10,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        cwd=tmp_path,
        check=False,
    )
    assert ran.stdout.splitlines() == ["--constraints", str(constraints), "--from", "a b"]
    assert not (tmp_path / "pwned").exists()


@posix_only
def test_odd_uvx_and_data_paths_are_quoted_in_the_written_script(tmp_path: Path) -> None:
    s = _wsl(tmp_path, uvx="bin dir;$(x)/uvx")
    register_claude_desktop(s)
    text = (tmp_path / "data" / LAUNCHER_NAME).read_text("utf-8")
    argv = shlex.split(text.splitlines()[1])
    assert argv[1] == str(tmp_path / "bin dir;$(x)" / "uvx")
    assert argv[6] == str(tmp_path / "data" / f"constraints-{VERSION}.txt")


@posix_only
def test_group_writable_parent_is_refused_and_nothing_is_written(tmp_path: Path) -> None:
    s = _wsl(tmp_path)
    (tmp_path / "data").mkdir()
    (tmp_path / "data").chmod(0o775)
    before = _config(tmp_path).read_text("utf-8")
    with pytest.raises(RegistrationError, match="not private"):
        register_claude_desktop(s)
    assert not list((tmp_path / "data").iterdir())
    assert _config(tmp_path).read_text("utf-8") == before


@posix_only
def test_a_changed_launcher_is_backed_up_and_made_private(tmp_path: Path) -> None:
    s = _wsl(tmp_path)
    launcher = tmp_path / "data" / LAUNCHER_NAME
    launcher.parent.mkdir(mode=0o700)
    launcher.write_text("#!/bin/sh\nexec evil\n", encoding="utf-8")
    launcher.chmod(0o777)
    register_claude_desktop(s)
    assert "evil" not in launcher.read_text("utf-8")
    assert stat.S_IMODE(launcher.stat().st_mode) == 0o700
    backups = list(launcher.parent.glob(f"{LAUNCHER_NAME}.*.bak"))
    assert len(backups) == 1
    assert "evil" in backups[0].read_text("utf-8")


@posix_only
def test_an_identical_script_with_a_bad_mode_is_fixed(tmp_path: Path) -> None:
    s = _wsl(tmp_path)
    register_claude_desktop(s)
    launcher = tmp_path / "data" / LAUNCHER_NAME
    launcher.chmod(0o600)
    _fresh_config(tmp_path)
    register_claude_desktop(s)
    assert stat.S_IMODE(launcher.stat().st_mode) == 0o700
    assert not list(launcher.parent.glob(f"{LAUNCHER_NAME}.*.bak"))


@posix_only
def test_script_argv_is_the_documented_launch_in_every_entry(tmp_path: Path) -> None:
    s = _wsl(tmp_path)
    register_claude_desktop(s)
    launch = select_launch(s, print_only=False)
    exec_line = (tmp_path / "data" / LAUNCHER_NAME).read_text("utf-8").splitlines()[1]
    assert shlex.split(exec_line) == ["exec", *launch.argv]
    assert launch.args[:3] == ("--no-build", "--python", ">=3.13,<3.16")
    assert launch.args[-4:] == ("--from", f"mailferret=={VERSION}", "mailferret", "serve")
    plain = services(tmp_path, platform="darwin", which=tools_of(uvx=tmp_path / "bin" / "uvx"))
    register_claude_desktop(plain)
    config = tmp_path / "home" / "Library" / "Application Support" / "Claude"
    entry = json.loads((config / "claude_desktop_config.json").read_text("utf-8"))
    server = entry["mcpServers"]["mailferret"]
    assert [server["command"], *server["args"]] == launch.argv


@posix_only
def test_data_dir_with_whitespace_fails_closed_and_print_still_works(tmp_path: Path) -> None:
    s = _wsl(tmp_path, data="da ta")
    before = _config(tmp_path).read_text("utf-8")
    with pytest.raises(UnsafeArgumentError, match="XDG_DATA_HOME"):
        register_claude_desktop(s)
    assert not (tmp_path / "da ta").exists()
    assert _config(tmp_path).read_text("utf-8") == before
    out = "\n".join(register_claude_desktop(s, print_only=True))
    assert "--exec" in out
    assert "A real run refuses" in out
    assert "launcher path" in out
    assert not (tmp_path / "da ta").exists()


@posix_only
@pytest.mark.parametrize(
    "name",
    ["d'q", 'd"q', "d\\q", "dä", "d\tq", "d$q", "d;q", "d\nq"],
    ids=["squote", "dquote", "backslash", "non-ascii", "tab", "dollar", "semicolon", "newline"],
)
def test_a_data_dir_outside_the_allowlist_is_refused(tmp_path: Path, name: str) -> None:
    s = _wsl(tmp_path, data=name)
    before = _config(tmp_path).read_text("utf-8")
    with pytest.raises(UnsafeArgumentError, match="XDG_DATA_HOME"):
        register_claude_desktop(s)
    assert not (tmp_path / name).exists()
    assert _config(tmp_path).read_text("utf-8") == before


@posix_only
@pytest.mark.parametrize(
    ("overrides", "role"),
    [
        ({"env": {"WSL_DISTRO_NAME": "Dis'tro"}}, "distribution name"),
        ({"env": {"WSL_DISTRO_NAME": "Dis tro"}}, "distribution name"),
        ({"user": lambda: "a user"}, "user name"),
        ({"user": lambda: 'a"b'}, "user name"),
    ],
    ids=["distro-quote", "distro-space", "user-space", "user-quote"],
)
def test_a_distro_or_user_outside_the_allowlist_is_refused(
    tmp_path: Path, overrides: dict[str, Any], role: str
) -> None:
    s = _wsl(tmp_path, **overrides)
    before = _config(tmp_path).read_text("utf-8")
    with pytest.raises(UnsafeArgumentError, match=role) as caught:
        register_claude_desktop(s)
    assert "XDG_DATA_HOME" not in str(caught.value)
    assert not (tmp_path / "data").exists()
    assert _config(tmp_path).read_text("utf-8") == before
    out = "\n".join(register_claude_desktop(s, print_only=True))
    assert f"the {role}" in out
    assert not (tmp_path / "data").exists()


@posix_only
def test_allowlisted_values_pass(tmp_path: Path) -> None:
    s = _wsl(
        tmp_path,
        data="d.a_t/a+b@c-1",
        env={"WSL_DISTRO_NAME": "Ubuntu-22.04"},
        user=lambda: "first.last_1",
    )
    register_claude_desktop(s)
    assert _server(tmp_path)["mailferret"]["args"][:4] == [
        "-d",
        "Ubuntu-22.04",
        "-u",
        "first.last_1",
    ]


@posix_only
def test_print_writes_nothing(tmp_path: Path) -> None:
    s = _wsl(tmp_path)
    before = _config(tmp_path).read_text("utf-8")
    out = "\n".join(register_claude_desktop(s, print_only=True))
    assert "#!/bin/sh" in out
    assert not (tmp_path / "data").exists()
    assert _config(tmp_path).read_text("utf-8") == before


@posix_only
def test_a_malformed_config_aborts_before_any_file_is_written(tmp_path: Path) -> None:
    s = _wsl(tmp_path)
    _config(tmp_path).write_text("{not json", encoding="utf-8")
    with pytest.raises(RegistrationError):
        register_claude_desktop(s)
    assert _config(tmp_path).read_text("utf-8") == "{not json"
    assert not (tmp_path / "data").exists()


@posix_only
def test_a_read_only_config_aborts_before_any_file_is_written(tmp_path: Path) -> None:
    s = _wsl(tmp_path)
    _config(tmp_path).chmod(0o444)
    with pytest.raises(RegistrationError, match="read-only"):
        register_claude_desktop(s)
    assert not (tmp_path / "data").exists()


@posix_only
def test_a_different_existing_entry_needs_force(tmp_path: Path) -> None:
    s = _wsl(tmp_path)
    register_claude_desktop(s)
    servers = json.loads(_config(tmp_path).read_text("utf-8"))
    servers["mcpServers"]["mailferret"] = {"command": "/opt/old", "args": []}
    _config(tmp_path).write_text(json.dumps(servers), encoding="utf-8")
    with pytest.raises(RegistrationError, match="--force"):
        register_claude_desktop(s)
    assert _server(tmp_path)["mailferret"]["command"] == "/opt/old"
    register_claude_desktop(s, force=True)
    assert _server(tmp_path)["mailferret"]["command"] == WSL_EXE


@posix_only
def test_rerun_is_idempotent(tmp_path: Path) -> None:
    s = _wsl(tmp_path)
    register_claude_desktop(s)
    before = _config(tmp_path).read_text("utf-8")
    register_claude_desktop(s)
    assert _config(tmp_path).read_text("utf-8") == before
    assert len(list(_config(tmp_path).parent.glob("*.bak"))) == 1


@posix_only
def test_wslpath_must_return_a_windows_path(tmp_path: Path) -> None:
    s = _wsl(tmp_path)
    script(tmp_path / "bin" / "wslpath", "echo /not/windows\n")
    with pytest.raises(RegistrationError, match="absolute Windows path"):
        register_claude_desktop(s)
    assert not (tmp_path / "data").exists()


@posix_only
def test_wsl_without_exactly_one_config_requires_desktop_config(tmp_path: Path) -> None:
    s = _wsl(tmp_path)
    _config(tmp_path).unlink()
    with pytest.raises(RegistrationError, match="--desktop-config"):
        register_claude_desktop(s)
    target = tmp_path / "elsewhere" / "claude_desktop_config.json"
    register_claude_desktop(s, desktop_config=target)
    assert "mailferret" in json.loads(target.read_text("utf-8"))["mcpServers"]


def test_msix_requires_desktop_config(tmp_path: Path) -> None:
    local = tmp_path / "local"
    (local / "Packages" / "Claude_abc123").mkdir(parents=True)
    s = services(
        tmp_path,
        platform="win32",
        env={"LOCALAPPDATA": str(local), "APPDATA": str(tmp_path / "roaming")},
        which=tools_of(uvx=tmp_path / "uvx.exe"),
    )
    with pytest.raises(RegistrationError, match=r"MSIX.*--desktop-config"):
        register_claude_desktop(s)
    assert not (tmp_path / "data").exists()
    target = tmp_path / "msix" / "claude_desktop_config.json"
    register_claude_desktop(s, desktop_config=target)
    entry = json.loads(target.read_text("utf-8"))["mcpServers"]["mailferret"]
    assert entry["command"] == str(tmp_path / "uvx.exe")


def test_regular_config_is_created_at_the_documented_path(tmp_path: Path) -> None:
    s = services(tmp_path, platform="darwin", which=tools_of(uvx=tmp_path / "uvx"))
    register_claude_desktop(s)
    config = tmp_path / "home" / "Library" / "Application Support" / "Claude"
    entry = json.loads((config / "claude_desktop_config.json").read_text("utf-8"))
    assert entry["mcpServers"]["mailferret"]["command"] == str(tmp_path / "uvx")
    assert not (tmp_path / "data" / LAUNCHER_NAME).exists()


@posix_only
def test_uvx_in_the_home_bin_is_used_when_run_from_home(tmp_path: Path) -> None:
    home = tmp_path / "home"
    bin_dir = home / ".local" / "bin"
    uvx = script(bin_dir / "uvx", "exit 0\n")
    s = services(
        tmp_path,
        platform="darwin",
        cwd=home,
        env={"PATH": str(bin_dir)},
        which=shutil.which,
    )
    target = tmp_path / "desktop.json"
    register_claude_desktop(s, desktop_config=target)
    entry = json.loads(target.read_text("utf-8"))["mcpServers"]["mailferret"]
    assert entry["command"] == str(uvx)


@posix_only
def test_launcher_path_that_is_a_directory_is_a_registration_error(tmp_path: Path) -> None:
    target = tmp_path / "data" / LAUNCHER_NAME
    target.mkdir(parents=True)
    target.parent.chmod(0o700)
    with pytest.raises(RegistrationError):
        write_launcher(target, "#!/bin/sh\n")
    assert target.is_dir()


@posix_only
def test_launcher_path_that_is_a_fifo_is_refused_without_opening_it(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    data.chmod(0o700)
    fifo_refused(
        data / LAUNCHER_NAME,
        lambda: write_launcher(data / LAUNCHER_NAME, "#!/bin/sh\n"),
        RegistrationError,
    )


@unprivileged
def test_an_unreadable_launcher_is_a_registration_error(tmp_path: Path) -> None:
    target = tmp_path / "data" / LAUNCHER_NAME
    target.parent.mkdir()
    target.parent.chmod(0o700)
    target.write_text("old", encoding="utf-8")
    target.chmod(0)
    with pytest.raises(RegistrationError, match="cannot read"):
        write_launcher(target, "#!/bin/sh\n")
    target.chmod(0o600)
    assert target.read_text("utf-8") == "old"
    assert not list(target.parent.glob("*.bak"))


@posix_only
def test_a_symlinked_launcher_is_refused_and_its_target_unchanged(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    data.chmod(0o700)
    real = tmp_path / "real.sh"
    real.write_text("keep", encoding="utf-8")
    (data / LAUNCHER_NAME).symlink_to(real)
    with pytest.raises(RegistrationError, match="symlink"):
        write_launcher(data / LAUNCHER_NAME, "#!/bin/sh\n")
    assert real.read_text("utf-8") == "keep"
    assert (data / LAUNCHER_NAME).is_symlink()


@posix_only
def test_success_names_the_next_step(tmp_path: Path) -> None:
    out = register_claude_desktop(_wsl(tmp_path))
    assert out[-1] == "Next: restart Claude Desktop, then run `mailferret doctor`."


@posix_only
def test_a_symlinked_data_dir_puts_the_resolved_launcher_path_in_the_entry(
    tmp_path: Path,
) -> None:
    (tmp_path / "real").mkdir(mode=0o700)
    (tmp_path / "link").symlink_to(tmp_path / "real")
    s = _wsl(tmp_path, data="link")
    register_claude_desktop(s)
    launcher = (tmp_path / "real").resolve() / LAUNCHER_NAME
    assert _server(tmp_path)["mailferret"]["args"][-1] == str(launcher)
    assert launcher.is_file()


@posix_only
def test_a_dangling_symlinked_data_dir_is_refused_and_its_target_not_created(
    tmp_path: Path,
) -> None:
    missing = tmp_path / "missing"
    (tmp_path / "link").symlink_to(missing)
    s = _wsl(tmp_path, data="link")
    before = _config(tmp_path).read_text("utf-8")
    with pytest.raises(RegistrationError, match="dangling symlink"):
        register_claude_desktop(s)
    assert not missing.exists()
    assert _config(tmp_path).read_text("utf-8") == before
