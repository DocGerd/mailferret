"""scripts/wheel_coverage.py on fixture lock snippets and on the real lock (A§9.2, T-13)."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import pytest

from tests.unit.plugin.support import REPO, load_script

wc = load_script("wheel_coverage")

MINORS = [13, 14, 15]
PLATFORM_TAGS = {
    "linux-x86_64": "manylinux_2_17_x86_64.manylinux2014_x86_64",
    "linux-aarch64": "manylinux_2_17_aarch64.manylinux2014_aarch64",
    "windows-x86_64": "win_amd64",
    "macos-arm64": "macosx_11_0_arm64",
}
INTERPRETER_TAGS = [
    "cp313-cp313",
    "cp314-cp314",
    "cp315-cp315",
    "cp314-cp314t",
    "cp315-cp315t",
]


def wheels(
    name: str, interpreters: list[str] | None = None, platforms: list[str] | None = None
) -> list[dict[str, str]]:
    return [
        {"url": f"https://example.com/{name}-1.0-{i}-{PLATFORM_TAGS[p]}.whl"}
        for i in interpreters or INTERPRETER_TAGS
        for p in platforms or list(PLATFORM_TAGS)
    ]


def pkg(
    name: str,
    deps: list[dict[str, Any]] | None = None,
    wheel_list: list[dict[str, str]] | None = None,
    **extra: Any,
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "name": name,
        "version": "1.0",
        "source": {"registry": "https://example.com/simple"},
        "dependencies": deps or [],
        "wheels": wheel_list if wheel_list is not None else wheels(name),
    }
    return {**entry, **extra}


def lock(
    *packages: dict[str, Any], root_deps: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    root = {
        "name": "app",
        "version": "1.0",
        "source": {"editable": "."},
        "dependencies": root_deps if root_deps is not None else [{"name": "native"}],
        "dev-dependencies": {"dev": [{"name": "devtool"}]},
    }
    return {"package": [root, *packages]}


def gaps(lk: dict[str, Any]) -> tuple[list[str], list[str]]:
    return wc.gaps(lk, MINORS, frozenset())


def test_fully_covered_lock_has_no_gaps() -> None:
    assert gaps(lock(pkg("native"), pkg("devtool"))) == ([], [])


@pytest.mark.parametrize("platform", list(PLATFORM_TAGS))
def test_a_missing_platform_is_reported(platform: str) -> None:
    others = [p for p in PLATFORM_TAGS if p != platform]
    missing, _ = gaps(lock(pkg("native", wheel_list=wheels("native", platforms=others))))
    assert missing
    assert all(f"no wheel for {platform}" in line for line in missing)


@pytest.mark.parametrize(
    ("dropped", "label"),
    [("cp313-cp313", "3.13"), ("cp314-cp314", "3.14"), ("cp314-cp314t", "3.14t")],
)
def test_a_missing_interpreter_is_reported(dropped: str, label: str) -> None:
    kept = [i for i in INTERPRETER_TAGS if i != dropped]
    missing, _ = gaps(lock(pkg("native", wheel_list=wheels("native", interpreters=kept))))
    assert missing
    assert all(line.endswith(f"python {label}") for line in missing)


def test_abi3_covers_gil_minors_from_its_floor_but_not_free_threaded() -> None:
    abi3 = wheels("native", interpreters=["cp310-abi3"])
    missing, _ = gaps(lock(pkg("native", wheel_list=abi3)))
    assert {line.rsplit("python ", 1)[1] for line in missing} == {"3.14t", "3.15t"}
    too_new = wheels("native", interpreters=["cp314-abi3"])
    missing, _ = gaps(lock(pkg("native", wheel_list=too_new)))
    assert any(line.endswith("python 3.13") for line in missing)


def test_abi3t_covers_free_threaded_from_cp315_only() -> None:
    abi3t = wheels("native", interpreters=["cp310-abi3", "cp315-abi3.abi3t"])
    missing, _ = gaps(lock(pkg("native", wheel_list=abi3t)))
    assert {line.rsplit("python ", 1)[1] for line in missing} == {"3.14t"}


def test_a_package_without_wheels_is_reported() -> None:
    missing, _ = gaps(lock(pkg("native", wheel_list=[])))
    assert missing
    assert all(line.startswith("native: no wheel") for line in missing)


def test_pure_python_packages_need_no_platform_wheels() -> None:
    pure = [{"url": "https://example.com/native-1.0-py3-none-any.whl"}]
    assert gaps(lock(pkg("native", wheel_list=pure))) == ([], [])


def test_platform_specific_py3_none_wheels_count() -> None:
    tool = wheels("native", interpreters=["py3-none"])
    assert gaps(lock(pkg("native", wheel_list=tool))) == ([], [])


def test_dev_only_packages_are_out_of_scope() -> None:
    assert gaps(lock(pkg("native"), pkg("devtool", wheel_list=[]))) == ([], [])


def test_edge_markers_pick_the_targets() -> None:
    win_only = pkg("winlib", wheel_list=wheels("winlib", platforms=["windows-x86_64"]))
    root_deps = [{"name": "winlib", "marker": "sys_platform == 'win32'"}]
    assert gaps(lock(win_only, root_deps=root_deps)) == ([], [])
    unmarked = [{"name": "winlib"}]
    missing, _ = gaps(lock(win_only, root_deps=unmarked))
    assert any("linux-x86_64" in line for line in missing)


def test_python_version_marker_limits_the_minors() -> None:
    tags = ["cp313-cp313", "cp314-cp314", "cp314-cp314t"]
    old_only = pkg("oldlib", wheel_list=wheels("oldlib", interpreters=tags))
    root_deps = [{"name": "oldlib", "marker": "python_full_version < '3.15'"}]
    assert gaps(lock(old_only, root_deps=root_deps)) == ([], [])


def test_extras_are_followed() -> None:
    jwt = pkg("pyjwt", wheel_list=[{"url": "https://example.com/pyjwt-1.0-py3-none-any.whl"}])
    jwt["optional-dependencies"] = {"crypto": [{"name": "native"}]}
    broken = pkg("native", wheel_list=[])
    with_extra = [{"name": "pyjwt", "extra": ["crypto"]}]
    missing, _ = gaps(lock(jwt, broken, root_deps=with_extra))
    assert missing
    assert gaps(lock(jwt, broken, root_deps=[{"name": "pyjwt"}])) == ([], [])


def test_known_gap_is_reported_as_stale_once_covered() -> None:
    covered = pkg("pywin32", wheel_list=wheels("pywin32"))
    root_deps = [{"name": "pywin32"}]
    missing, stale = wc.gaps(lock(covered, root_deps=root_deps), MINORS, wc.KNOWN_GAPS)
    assert missing == []
    assert stale
    assert all(line.startswith("pywin32: KNOWN_GAPS") for line in stale)


def test_known_gap_is_tolerated_while_it_exists() -> None:
    free_threaded = {"cp314-cp314t", "cp315-cp315t"}
    kept = [i for i in INTERPRETER_TAGS if i not in free_threaded]
    gap_win = [{"url": f"https://example.com/pywin32-1.0-{i}-win_amd64.whl"} for i in kept]
    others = wheels("pywin32", platforms=["linux-x86_64", "linux-aarch64", "macos-arm64"])
    gap_lock = lock(pkg("pywin32", wheel_list=gap_win + others), root_deps=[{"name": "pywin32"}])
    assert wc.gaps(gap_lock, MINORS, wc.KNOWN_GAPS) == ([], [])
    assert gaps(gap_lock)[0]


@pytest.mark.parametrize(
    ("marker", "linux", "windows"),
    [
        ("sys_platform == 'linux'", True, False),
        ("sys_platform != 'win32' and python_full_version >= '3.14'", True, False),
        (
            "(sys_platform == 'linux' or sys_platform == 'win32') and os_name != 'x'",
            True,
            True,
        ),
        ("platform_python_implementation == 'PyPy'", False, False),
    ],
)
def test_marker_evaluation(marker: str, linux: bool, windows: bool) -> None:
    assert wc.holds(marker, "linux-x86_64", 14, False) is linux
    assert wc.holds(marker, "windows-x86_64", 14, False) is windows


@pytest.mark.parametrize(
    "marker",
    [
        "extra == 'x'",
        "sys_platform == 'linux' and",
        "'linux' == sys_platform",
        "sys_platform < 'linux'",
        "python_full_version >= '3.14.2'",
        "sys_platform in 'linux'",
    ],
)
def test_unknown_marker_forms_fail_closed(marker: str) -> None:
    with pytest.raises(wc.CannotCheck):
        wc.holds(marker, "linux-x86_64", 14, False)


def test_free_threaded_legs_start_at_the_first_supported_minor() -> None:
    assert [label for label, _, _ in wc.interpreters([13, 14, 15])] == [
        "3.13",
        "3.14",
        "3.15",
        "3.14t",
        "3.15t",
    ]


def test_the_real_lock_is_covered() -> None:
    assert wc.main(["--repo", str(REPO)]) == 0


def test_main_reports_gaps_with_exit_1(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    shutil.copytree(REPO / ".github", tmp_path / ".github")
    text = (REPO / "uv.lock").read_text(encoding="utf-8")
    assert "lxml-" in text
    broken = "\n".join(
        line
        for line in text.splitlines()
        if not ("lxml-" in line and "win_amd64" in line and "cp314-cp314-" in line)
    )
    (tmp_path / "uv.lock").write_text(broken + "\n", encoding="utf-8")
    assert wc.main(["--repo", str(tmp_path)]) == 1
    assert "lxml: no wheel for windows-x86_64, python 3.14" in capsys.readouterr().err


def test_main_cannot_check_without_a_lock(tmp_path: Path) -> None:
    shutil.copytree(REPO / ".github", tmp_path / ".github")
    assert wc.main(["--repo", str(tmp_path)]) == 2


def test_platforms_are_the_supported_four() -> None:
    """R§7, A§5: macOS x86_64 and Windows arm64 have no cryptography wheel."""
    assert set(wc.PLATFORMS) == {
        "linux-x86_64",
        "linux-aarch64",
        "windows-x86_64",
        "macos-arm64",
    }
