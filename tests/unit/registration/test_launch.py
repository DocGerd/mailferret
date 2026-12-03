from __future__ import annotations

import importlib.util
import json
import os
import shlex
import stat
import tomllib
from pathlib import Path
from types import ModuleType

import pytest

from mailferret.registration import RegistrationError
from mailferret.registration.launch import (
    PYTHON_RANGE,
    LaunchError,
    constraints_target,
    install_constraints,
    packaged_constraints,
    prepare_data_dir,
    select_launch,
)
from mailferret.registration.runtime import persistent_mailferret
from tests.unit.registration.support import (
    VERSION,
    fifo_refused,
    posix_only,
    services,
    tools_of,
    unprivileged,
)

REPO = Path(__file__).resolve().parents[3]


def test_uvx_launch_is_the_documented_form_with_an_absolute_constraints_path(
    tmp_path: Path,
) -> None:
    s = services(tmp_path, which=tools_of(uvx=tmp_path / "bin dir;x" / "uvx"))
    launch = select_launch(s, print_only=False)
    constraints = tmp_path / "data" / f"constraints-{VERSION}.txt"
    assert launch.argv == [
        str(tmp_path / "bin dir;x" / "uvx"),
        "--no-build",
        "--python",
        ">=3.13,<3.16",
        "--constraints",
        str(constraints),
        "--from",
        f"mailferret=={VERSION}",
        "mailferret",
        "serve",
    ]
    assert shlex.split(shlex.join(launch.argv)) == launch.argv
    assert launch.constraints == constraints


def _script_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "plugin_versions", REPO / "scripts" / "plugin_versions.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_python_range_is_the_requires_python_floor_to_the_newest_ci_minor_plus_one() -> None:
    minors = _script_module().ci_minors(
        (REPO / ".github" / "workflows" / "ci.yml").read_text("utf-8")
    )
    requires = tomllib.loads((REPO / "pyproject.toml").read_text("utf-8"))["project"][
        "requires-python"
    ]
    expected = f">=3.{minors[0]},<3.{minors[-1] + 1}"
    assert expected == PYTHON_RANGE
    assert requires == f">=3.{minors[0]}"


def test_python_range_matches_the_plugin_launch() -> None:
    mcp = REPO / "plugin" / ".mcp.json"
    args = json.loads(mcp.read_text("utf-8"))["mcpServers"]["mailferret"]["args"]
    assert args[args.index("--python") + 1] == PYTHON_RANGE


def test_unreleased_version_falls_to_the_persistent_install(tmp_path: Path) -> None:
    exe = tmp_path / "venv" / "bin" / "mailferret"
    s = services(
        tmp_path,
        which=tools_of(uvx=tmp_path / "uvx"),
        is_release=lambda _v: False,
        persistent=lambda: exe,
    )
    launch = select_launch(s, print_only=False)
    assert launch.argv == [str(exe), "serve"]
    assert launch.constraints is None


def test_no_uvx_and_no_persistent_install_refuses_but_prints(tmp_path: Path) -> None:
    s = services(tmp_path)
    with pytest.raises(LaunchError):
        select_launch(s, print_only=False)
    shown = select_launch(s, print_only=True)
    assert shown.command == "uvx"
    assert not shown.absolute


def test_release_check_is_skipped_without_uvx(tmp_path: Path) -> None:
    def boom(_v: str) -> bool:
        raise AssertionError("network used")

    with pytest.raises(LaunchError):
        select_launch(services(tmp_path, is_release=boom), print_only=False)


def _venv(root: Path) -> Path:
    exe = root / "bin" / "mailferret"
    exe.parent.mkdir(parents=True)
    exe.write_text("")
    return root


def test_persistent_install_needs_a_venv_outside_the_uv_cache(tmp_path: Path) -> None:
    venv = _venv(tmp_path / "tools" / "mailferret")
    kwargs = {
        "base_prefix": "/usr",
        "env": {},
        "cache_dirs": [tmp_path / "cache"],
        "platform": "linux",
    }
    assert persistent_mailferret(prefix=str(venv), **kwargs) == venv / "bin" / "mailferret"
    assert persistent_mailferret(prefix="/usr", **kwargs) is None


@pytest.mark.parametrize("part", ["archive-v0", "environments-v2", "builds-v0"])
def test_uv_cache_layouts_are_not_persistent(tmp_path: Path, part: str) -> None:
    venv = _venv(tmp_path / part / "abc")
    assert (
        persistent_mailferret(
            prefix=str(venv), base_prefix="/usr", env={}, cache_dirs=[], platform="linux"
        )
        is None
    )


def test_uv_cache_dir_override_is_not_persistent(tmp_path: Path) -> None:
    venv = _venv(tmp_path / "mycache" / "x")
    result = persistent_mailferret(
        prefix=str(venv),
        base_prefix="/usr",
        env={"UV_CACHE_DIR": str(tmp_path / "mycache")},
        cache_dirs=[],
        platform="linux",
    )
    assert result is None


def test_constraints_are_copied_once_and_a_changed_file_is_backed_up(tmp_path: Path) -> None:
    target = prepare_data_dir(tmp_path / "data") / f"constraints-{VERSION}.txt"
    assert install_constraints(target) is None
    assert target.read_text("utf-8") == packaged_constraints()
    assert "==" in packaged_constraints()
    assert install_constraints(target) is None
    target.write_text("stale", encoding="utf-8")
    backup = install_constraints(target)
    assert backup is not None
    assert backup.read_text("utf-8") == "stale"
    assert target.read_text("utf-8") == packaged_constraints()


def test_constraints_target_that_is_a_directory_is_a_registration_error(tmp_path: Path) -> None:
    target = prepare_data_dir(tmp_path / "data") / f"constraints-{VERSION}.txt"
    target.mkdir()
    with pytest.raises(RegistrationError):
        install_constraints(target)
    assert target.is_dir()


@posix_only
def test_constraints_target_that_is_a_fifo_is_refused_without_opening_it(tmp_path: Path) -> None:
    target = prepare_data_dir(tmp_path / "data") / f"constraints-{VERSION}.txt"
    fifo_refused(target, lambda: install_constraints(target), RegistrationError)


@unprivileged
def test_an_unreadable_constraints_file_is_a_registration_error(tmp_path: Path) -> None:
    target = prepare_data_dir(tmp_path / "data") / f"constraints-{VERSION}.txt"
    target.write_text("stale", encoding="utf-8")
    target.chmod(0)
    with pytest.raises(RegistrationError, match="cannot read"):
        install_constraints(target)
    target.chmod(0o600)
    assert target.read_text("utf-8") == "stale"
    assert not list(target.parent.glob("*.bak"))


@posix_only
def test_a_symlinked_constraints_target_is_refused_and_its_target_unchanged(
    tmp_path: Path,
) -> None:
    data = prepare_data_dir(tmp_path / "data")
    real = tmp_path / "real.txt"
    real.write_text("keep", encoding="utf-8")
    target = data / f"constraints-{VERSION}.txt"
    target.symlink_to(real)
    with pytest.raises(RegistrationError, match="symlink"):
        install_constraints(target)
    assert real.read_text("utf-8") == "keep"
    assert target.is_symlink()


@posix_only
def test_data_dir_is_private_and_a_group_writable_one_is_refused(tmp_path: Path) -> None:
    data = prepare_data_dir(tmp_path / "a" / "data")
    assert stat.S_IMODE(data.stat().st_mode) == 0o700
    assert os.geteuid() == data.stat().st_uid
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o775)
    with pytest.raises(RegistrationError):
        prepare_data_dir(shared)
    assert not any(shared.iterdir())


def test_windows_looks_for_the_scripts_directory(tmp_path: Path) -> None:
    exe = tmp_path / "venv" / "Scripts" / "mailferret.exe"
    exe.parent.mkdir(parents=True)
    exe.write_text("")
    result = persistent_mailferret(
        prefix=str(tmp_path / "venv"),
        base_prefix=str(tmp_path / "base"),
        env={},
        cache_dirs=[],
        platform="win32",
    )
    assert result == exe


def test_windows_binaries_under_the_wsl_mount_are_not_found(tmp_path: Path) -> None:
    from mailferret.registration.runtime import find_tool

    inside = str(tmp_path / "mnt" / "c" / "claude.exe")
    outside = str(tmp_path / "bin" / "claude")
    wsl = services(tmp_path, which=lambda _n, path=None: inside)
    assert find_tool(wsl, "claude") is None
    assert find_tool(services(tmp_path, which=lambda _n, path=None: outside), "claude") == outside
    assert find_tool(services(tmp_path, which=lambda _n, path=None: None), "claude") is None


@posix_only
@pytest.mark.parametrize("mode", [0o660, 0o606])
def test_an_identical_constraints_file_that_is_group_or_other_writable_is_refused(
    tmp_path: Path, mode: int
) -> None:
    target = prepare_data_dir(tmp_path / "data") / f"constraints-{VERSION}.txt"
    assert install_constraints(target) is None
    target.chmod(mode)
    with pytest.raises(RegistrationError, match="not private"):
        install_constraints(target)
    assert target.read_text("utf-8") == packaged_constraints()
    assert not list(target.parent.glob("*.bak"))


@posix_only
def test_an_identical_constraints_file_owned_by_someone_else_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = prepare_data_dir(tmp_path / "data") / f"constraints-{VERSION}.txt"
    assert install_constraints(target) is None
    monkeypatch.setattr("mailferret.registration.launch.euid", lambda: os.geteuid() + 1)
    with pytest.raises(RegistrationError, match="not private"):
        install_constraints(target)
    assert not list(target.parent.glob("*.bak"))


@posix_only
def test_a_symlinked_data_dir_is_resolved_once(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir(mode=0o700)
    link = tmp_path / "link"
    link.symlink_to(real)
    assert prepare_data_dir(link) == real.resolve()
    s = services(tmp_path, data_dir=link)
    assert constraints_target(s) == real.resolve() / f"constraints-{VERSION}.txt"


@posix_only
@pytest.mark.parametrize("depth", [0, 1])
def test_a_dangling_symlinked_data_dir_is_refused_and_its_target_not_created(
    tmp_path: Path, depth: int
) -> None:
    missing = tmp_path / "missing"
    link = tmp_path / "link"
    link.symlink_to(missing)
    with pytest.raises(RegistrationError, match="dangling symlink"):
        prepare_data_dir(link if depth == 0 else link / "data")
    assert not missing.exists()


@posix_only
def test_a_dangling_symlink_name_is_escaped_in_the_error(tmp_path: Path) -> None:
    link = tmp_path / "bad\x1b[31m\u202ename"
    link.symlink_to(tmp_path / "missing")
    with pytest.raises(RegistrationError) as caught:
        prepare_data_dir(link)
    message = str(caught.value)
    assert "dangling symlink" in message
    assert "bad?[31m?name" in message
    assert "\x1b" not in message
    assert "\u202e" not in message


_RAW_NAME = "bad\x1b[31m\u202ename"


@unprivileged
def test_the_name_of_a_data_dir_not_private_is_escaped_in_the_error(tmp_path: Path) -> None:
    open_dir = tmp_path / _RAW_NAME
    open_dir.mkdir()
    open_dir.chmod(0o777)
    link = tmp_path / "link"
    link.symlink_to(open_dir)
    with pytest.raises(RegistrationError) as caught:
        prepare_data_dir(link)
    message = str(caught.value)
    assert "not private to this user" in message
    assert "bad?[31m?name" in message
    assert "\x1b" not in message
    assert "\u202e" not in message


@posix_only
def test_the_name_of_a_symlinked_constraints_file_is_escaped_in_the_error(tmp_path: Path) -> None:
    target = tmp_path / _RAW_NAME
    target.symlink_to(tmp_path / "elsewhere")
    with pytest.raises(RegistrationError) as caught:
        install_constraints(target)
    message = str(caught.value)
    assert "is a symlink" in message
    assert "bad?[31m?name" in message
    assert "\x1b" not in message
    assert "\u202e" not in message


def test_a_dangling_junction_is_refused_like_a_dangling_symlink(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    junction = tmp_path / "junction"
    checked: list[str] = []

    def is_junction(self: Path) -> bool:
        checked.append(self.name)
        return self.name == "junction"

    monkeypatch.setattr(Path, "is_junction", is_junction)
    assert not junction.exists()
    for path in (junction, junction / "data"):
        with pytest.raises(RegistrationError, match="dangling symlink or junction"):
            prepare_data_dir(path)
    assert "junction" in checked
    assert not junction.exists()


def test_a_junction_to_an_existing_directory_is_not_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = tmp_path / "real"
    real.mkdir(mode=0o700)
    checked: list[str] = []

    def is_junction(self: Path) -> bool:
        checked.append(self.name)
        return self.name == "real"

    monkeypatch.setattr(Path, "is_junction", is_junction)
    assert prepare_data_dir(real) == real.resolve()
    assert "real" in checked
