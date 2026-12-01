from __future__ import annotations

import os
import shutil
import stat
from pathlib import Path
from typing import Any

from mailferret.registration.runtime import (
    Lookup,
    Services,
    find_tool,
    lookup_tool,
    search_path,
)
from tests.unit.registration.support import posix_only, services, tools_of

REGISTRATION = Path(__file__).resolve().parents[3] / "src" / "mailferret" / "registration"


def _exe(path: Path) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("", encoding="utf-8")
    path.chmod(stat.S_IRWXU)
    return str(path)


def _s(root: Path, path: str, **extra: Any) -> Services:
    return services(root, env={"PATH": path}, which=shutil.which, **extra)


def _fixed(root: Path, result: str | None, **extra: Any) -> Services:
    return services(root, which=lambda _n, path=None: result, **extra)


@posix_only
def test_a_tool_in_a_trusted_path_entry_is_found(tmp_path: Path) -> None:
    uvx = _exe(tmp_path / "bin" / "uvx")
    assert find_tool(_s(tmp_path, str(tmp_path / "bin")), "uvx") == uvx


@posix_only
def test_a_tool_planted_in_the_cwd_is_rejected(tmp_path: Path) -> None:
    (tmp_path / "project").mkdir()
    _exe(tmp_path / "project" / "uvx")
    _exe(tmp_path / "project" / "claude")
    for entry in (str(tmp_path / "project"), "", ".", os.pathsep):
        s = _s(tmp_path, entry)
        assert find_tool(s, "uvx") is None
        assert find_tool(s, "claude") is None


@posix_only
def test_relative_path_entries_are_dropped(tmp_path: Path) -> None:
    _exe(tmp_path / "project" / "rel" / "uvx")
    s = _s(tmp_path, os.pathsep.join(["rel", ".", "", str(tmp_path / "bin")]))
    assert search_path(s) == str(tmp_path / "bin")
    assert find_tool(s, "uvx") is None


@posix_only
def test_an_absolute_entry_below_the_cwd_is_kept(tmp_path: Path) -> None:
    uvx = _exe(tmp_path / ".local" / "bin" / "uvx")
    s = _s(tmp_path, str(tmp_path / ".local" / "bin"), cwd=tmp_path)
    assert find_tool(s, "uvx") == uvx


@posix_only
def test_the_cwd_entry_is_dropped_even_when_spelled_differently(tmp_path: Path) -> None:
    _exe(tmp_path / "project" / "uvx")
    link = tmp_path / "link"
    link.symlink_to(tmp_path / "project")
    assert find_tool(_s(tmp_path, str(link)), "uvx") is None


def test_a_relative_result_is_rejected(tmp_path: Path) -> None:
    assert find_tool(_fixed(tmp_path, "claude.EXE"), "claude") is None
    assert find_tool(_fixed(tmp_path, os.path.join(".", "uvx")), "uvx") is None


def test_a_result_in_the_cwd_is_rejected_but_one_below_it_is_not(tmp_path: Path) -> None:
    assert find_tool(_fixed(tmp_path, str(tmp_path / "project" / "uvx")), "uvx") is None
    below = str(tmp_path / "project" / "bin" / "uvx")
    assert find_tool(_fixed(tmp_path, below), "uvx") == below


def test_windows_binaries_under_the_wsl_mount_are_not_found(tmp_path: Path) -> None:
    outside = str(tmp_path / "bin" / "claude")
    assert find_tool(_fixed(tmp_path, str(tmp_path / "mnt" / "c" / "claude.exe")), "claude") is None
    assert find_tool(_fixed(tmp_path, outside), "claude") == outside
    assert find_tool(_fixed(tmp_path, None), "claude") is None


@posix_only
def test_a_symlink_into_the_wsl_mount_is_not_found(tmp_path: Path) -> None:
    target = _exe(tmp_path / "mnt" / "c" / "claude.exe")
    link = tmp_path / "bin" / "claude"
    link.parent.mkdir()
    link.symlink_to(target)
    assert find_tool(services(tmp_path, which=tools_of(claude=link)), "claude") is None


def test_only_exe_runs_on_windows(tmp_path: Path) -> None:
    cmd_path = tmp_path / "bin" / "claude.CMD"
    exe_path = tmp_path / "bin" / "claude.EXE"
    cmd = services(tmp_path, platform="win32", which=tools_of(claude=cmd_path))
    assert find_tool(cmd, "claude", exe_only=True) is None
    assert find_tool(cmd, "claude") == str(cmd_path)
    exe = services(tmp_path, platform="win32", which=tools_of(claude=exe_path))
    assert find_tool(exe, "claude", exe_only=True) == str(exe_path)


def test_registration_looks_tools_up_only_through_find_tool() -> None:
    offenders = [
        p.name
        for p in REGISTRATION.glob("*.py")
        if p.name != "runtime.py" and ".which(" in p.read_text("utf-8")
    ]
    assert offenders == []


@posix_only
def test_wsl_mount_entries_are_filtered_from_the_search_path(tmp_path: Path) -> None:
    _exe(tmp_path / "mnt" / "c" / "Windows" / "uvx")
    good = tmp_path / "bin"
    s = _s(tmp_path, os.pathsep.join([str(tmp_path / "mnt" / "c" / "Windows"), str(good)]))
    assert search_path(s) == str(good)
    assert find_tool(s, "uvx") is None


@posix_only
def test_excluded_is_told_apart_from_missing(tmp_path: Path) -> None:
    _exe(tmp_path / "project" / "uvx")
    planted = lookup_tool(_s(tmp_path, str(tmp_path / "project")), "uvx")
    assert planted.path is None
    assert planted.excluded is not None
    assert lookup_tool(_s(tmp_path, str(tmp_path / "bin")), "uvx") == Lookup(None, None)
    in_cwd = lookup_tool(_fixed(tmp_path, str(tmp_path / "project" / "uvx")), "uvx")
    assert in_cwd.excluded == "found in the current directory"


@posix_only
def test_the_default_mount_stays_excluded_when_the_mount_root_differs(tmp_path: Path) -> None:
    s = _fixed(tmp_path, "/mnt/c/Windows/claude.exe")
    assert find_tool(s, "claude") is None
    assert search_path(_s(tmp_path, "/mnt/c/Windows")) == ""


@posix_only
def test_every_configured_mount_root_is_excluded_besides_the_drive_root(tmp_path: Path) -> None:
    extra = tmp_path / "other"
    _exe(extra / "c" / "uvx")
    s = services(
        tmp_path,
        which=tools_of(uvx=extra / "c" / "uvx"),
        env={"PATH": str(extra / "c")},
        excluded_mounts=(extra,),
    )
    assert search_path(s) == ""
    assert find_tool(s, "uvx") is None
    assert find_tool(services(tmp_path, which=tools_of(uvx=extra / "c" / "uvx")), "uvx") is not None
