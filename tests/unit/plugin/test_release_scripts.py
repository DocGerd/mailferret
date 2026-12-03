"""Release gate scripts: tag check, dist check, constraints audit, launch smoke (A§9.4, T-13)."""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import sys
import sysconfig
import zipfile
from pathlib import Path
from typing import Any

import pytest

from tests.unit.plugin.support import REPO, load_script

release_check = load_script("release_check")
check_dist = load_script("check_dist")
audit_constraints = load_script("audit_constraints")
launch_smoke = load_script("launch_smoke")

VERSION = "1.2.3"


# --- release_check -------------------------------------------------------------------------


class Repo:
    def __init__(self, root: Path, version: str = VERSION) -> None:
        gitconfig = root / "gitconfig"
        gitconfig.write_text("[user]\n\tname = Test\n\temail = test@example.com\n")
        self.env = {
            **{k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
            "GIT_CONFIG_GLOBAL": str(gitconfig),
            "GIT_CONFIG_NOSYSTEM": "1",
        }
        self.path = root / "repo"
        self.path.mkdir()
        self.git("init", "-q", "-b", "main")
        (self.path / "pyproject.toml").write_text(
            f'[project]\nname = "mailferret"\nversion = "{version}"\n', encoding="utf-8"
        )
        (self.path / "CHANGELOG.md").write_text(
            f"## [Unreleased]\n\n## [{version}] - 2026-01-01\n\n### Added\n\n- A (#1).\n\n"
            f"[Unreleased]: https://example.com/r/compare/v{version}...HEAD\n",
            encoding="utf-8",
        )
        self.commit()

    def git(self, *args: str) -> str:
        return subprocess.run(  # noqa: S603
            ["git", "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false", *args],  # noqa: S607
            cwd=self.path,
            env=self.env,
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
        ).stdout

    def commit(self) -> None:
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", "c")

    def errors(self, tag: str) -> list[str]:
        saved = os.environ.copy()
        os.environ.update(self.env)
        try:
            return release_check.check(self.path, tag, "main")  # type: ignore[no-any-return]
        finally:
            os.environ.clear()
            os.environ.update(saved)


@pytest.fixture
def repo(tmp_path: Path) -> Repo:
    return Repo(tmp_path)


def test_a_tag_on_main_with_the_pyproject_version_passes(repo: Repo) -> None:
    repo.git("tag", f"v{VERSION}")
    assert repo.errors(f"v{VERSION}") == []


def test_tag_must_equal_the_pyproject_version(repo: Repo) -> None:
    assert any("!= pyproject version" in e for e in repo.errors("v1.2.4"))


def test_the_tag_needs_a_changelog_section(repo: Repo) -> None:
    (repo.path / "CHANGELOG.md").write_text("## [Unreleased]\n\n## [1.2.4] - 2026-01-01\n\n- A\n")
    assert repo.errors(f"v{VERSION}") == [f"CHANGELOG.md: no section [{VERSION}]"]


def test_an_empty_changelog_section_is_refused(repo: Repo) -> None:
    (repo.path / "CHANGELOG.md").write_text(
        f"## [Unreleased]\n\n## [{VERSION}] - 2026-01-01\n\n## [1.0.0] - 2026-01-01\n\n- A\n"
    )
    assert repo.errors(f"v{VERSION}") == [f"CHANGELOG.md: [{VERSION}] has no bullet"]
    (repo.path / "CHANGELOG.md").write_text(
        f"## [{VERSION}] - 2026-01-01\n\n[Unreleased]: https://example.com/x\n"
    )
    assert repo.errors(f"v{VERSION}") == [f"CHANGELOG.md: [{VERSION}] has no bullet"]


def test_a_section_of_only_headings_is_refused(repo: Repo) -> None:
    (repo.path / "CHANGELOG.md").write_text(
        f"## [Unreleased]\n\n## [{VERSION}] - 2026-01-01\n\n### Added\n\n### Fixed\n"
    )
    assert repo.errors(f"v{VERSION}") == [f"CHANGELOG.md: [{VERSION}] has no bullet"]


@pytest.mark.parametrize(
    "heading", [f"## [{VERSION}]-2026-01-01", f"## [{VERSION}] 2026-01-01", f"##  [{VERSION}]"]
)
def test_a_heading_the_notes_cannot_read_is_refused(repo: Repo, heading: str) -> None:
    (repo.path / "CHANGELOG.md").write_text(f"## [Unreleased]\n\n{heading}\n\n- A (#1).\n")
    assert repo.errors(f"v{VERSION}") == [f"CHANGELOG.md: no section [{VERSION}]"]


def test_a_missing_changelog_cannot_be_checked(repo: Repo) -> None:
    (repo.path / "CHANGELOG.md").unlink()
    with pytest.raises(release_check.CannotCheck, match=r"CHANGELOG\.md"):
        repo.errors(f"v{VERSION}")


def test_pending_fragments_are_refused_but_the_readme_is_not(repo: Repo) -> None:
    fragments = repo.path / "changelog.d"
    fragments.mkdir()
    (fragments / "README.md").write_text("readme\n")
    assert repo.errors(f"v{VERSION}") == []
    (fragments / "7.fixed.md").write_text("Fix (#7).\n")
    errors = repo.errors(f"v{VERSION}")
    assert len(errors) == 1 and "changelog.d/7.fixed.md is pending" in errors[0]


@pytest.mark.parametrize(
    "tag", ["v1.2", "v01.2.3", "v1.2.3-rc1", "1.2.3", "v1.2.3.4", "vX.Y.Z", ""]
)
def test_only_strict_release_tags_pass(repo: Repo, tag: str) -> None:
    assert repo.errors(tag) == [f"tag {tag!r} is not vX.Y.Z"]


def test_a_commit_off_main_is_refused(repo: Repo) -> None:
    repo.git("switch", "-q", "-c", "side")
    repo.commit()
    repo.git("tag", f"v{VERSION}")
    assert any("not reachable from main" in e for e in repo.errors(f"v{VERSION}"))


def test_checked_out_commit_must_be_the_tagged_one(repo: Repo) -> None:
    repo.git("tag", f"v{VERSION}")
    repo.commit()
    assert any("is not the commit of tag" in e for e in repo.errors(f"v{VERSION}"))


def test_missing_main_ref_cannot_be_checked(repo: Repo) -> None:
    repo.git("branch", "-m", "trunk")
    with pytest.raises(release_check.CannotCheck, match="not found"):
        repo.errors(f"v{VERSION}")


def test_shallow_clone_cannot_be_checked(repo: Repo, tmp_path: Path) -> None:
    repo.commit()
    shallow = tmp_path / "shallow"
    repo.git("clone", "-q", "--depth", "1", repo.path.as_uri(), str(shallow))
    with pytest.raises(release_check.CannotCheck, match="shallow"):
        release_check.check(shallow, f"v{VERSION}", "main")


# --- check_dist ----------------------------------------------------------------------------


def make_dist(root: Path, version: str = VERSION) -> Path:
    dist = root / "dist"
    dist.mkdir()
    (dist / ".gitignore").write_text("*\n")
    (dist / f"mailferret-{version}.tar.gz").write_bytes(b"sdist")
    info = f"mailferret-{version}.dist-info"
    with zipfile.ZipFile(dist / f"mailferret-{version}-py3-none-any.whl", "w") as zf:
        zf.writestr("mailferret/__init__.py", "")
        for name, content in check_dist.package_data(REPO / "src").items():
            zf.writestr(name, content)
        zf.writestr(
            f"{info}/METADATA",
            f"Name: mailferret\nVersion: {version}\nRequires-Python: >=3.13\n",
        )
        zf.writestr(
            f"{info}/entry_points.txt", "[console_scripts]\nmailferret = mailferret.cli:main\n"
        )
    return dist


def dist_repo(root: Path, version: str = VERSION) -> Path:
    repo = root / "src_repo"
    shutil.copytree(REPO / "src", repo / "src", ignore=shutil.ignore_patterns("__pycache__"))
    (repo / "pyproject.toml").write_text(
        f'[project]\nname = "mailferret"\nversion = "{version}"\nrequires-python = ">=3.13"\n',
        encoding="utf-8",
    )
    return repo


def rewrite_wheel(
    dist: Path, drop: str | None = None, replace: tuple[str, bytes] | None = None
) -> None:
    wheel = next(dist.glob("*.whl"))
    with zipfile.ZipFile(wheel) as zf:
        members = {n: zf.read(n) for n in zf.namelist()}
    members.pop(drop or "", None)
    if replace:
        members[replace[0]] = replace[1]
    with zipfile.ZipFile(wheel, "w") as zf:
        for name, content in members.items():
            zf.writestr(name, content)


def test_a_complete_dist_passes(tmp_path: Path) -> None:
    assert check_dist.check(dist_repo(tmp_path), make_dist(tmp_path), VERSION) == []


def test_package_data_includes_the_packaged_constraints() -> None:
    names = set(check_dist.package_data(REPO / "src"))
    assert "mailferret/registration/constraints.txt" in names


def test_missing_package_data_fails(tmp_path: Path) -> None:
    dist = make_dist(tmp_path)
    rewrite_wheel(dist, drop="mailferret/registration/constraints.txt")
    errors = check_dist.check(dist_repo(tmp_path), dist, VERSION)
    assert any("registration/constraints.txt is not shipped" in e for e in errors)


def test_py_typed_must_ship_even_when_the_source_tree_lacks_it(tmp_path: Path) -> None:
    dist = make_dist(tmp_path)
    rewrite_wheel(dist, drop="mailferret/py.typed")
    repo = dist_repo(tmp_path)
    (repo / "src" / "mailferret" / "py.typed").unlink()
    errors = check_dist.check(repo, dist, VERSION)
    assert any("no mailferret/py.typed" in e for e in errors)


def test_changed_package_data_fails(tmp_path: Path) -> None:
    dist = make_dist(tmp_path)
    rewrite_wheel(dist, replace=("mailferret/registration/constraints.txt", b"click==1.0\n"))
    errors = check_dist.check(dist_repo(tmp_path), dist, VERSION)
    assert any("differs from the source tree" in e for e in errors)


def test_a_platform_wheel_fails(tmp_path: Path) -> None:
    dist = make_dist(tmp_path)
    wheel = next(dist.glob("*.whl"))
    wheel.rename(dist / "mailferret-1.2.3-cp313-cp313-win_amd64.whl")
    assert any("py3-none-any" in e for e in check_dist.check(dist_repo(tmp_path), dist, VERSION))


def test_missing_sdist_extra_files_and_two_wheels_fail(tmp_path: Path) -> None:
    dist = make_dist(tmp_path)
    (dist / f"mailferret-{VERSION}.tar.gz").unlink()
    (dist / "stray.txt").write_text("x")
    shutil.copy(next(dist.glob("*.whl")), dist / "mailferret-1.2.3-py3-none-macosx.whl")
    errors = "\n".join(check_dist.check(dist_repo(tmp_path), dist, VERSION))
    assert "no mailferret-1.2.3.tar.gz" in errors
    assert "unexpected files ['stray.txt']" in errors
    assert "expected one wheel" in errors


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("Requires-Python: >=3.13", "Requires-Python: >=3.12"),
        ("Version: 1.2.3", "Version: 1.2.4"),
        ("Name: mailferret", "Name: mailferrets"),
    ],
)
def test_wrong_metadata_fails(tmp_path: Path, old: str, new: str) -> None:
    dist = make_dist(tmp_path)
    info = "mailferret-1.2.3.dist-info/METADATA"
    meta = "Name: mailferret\nVersion: 1.2.3\nRequires-Python: >=3.13\n".replace(old, new)
    rewrite_wheel(dist, replace=(info, meta.encode()))
    assert any("METADATA has no" in e for e in check_dist.check(dist_repo(tmp_path), dist, VERSION))


def test_missing_console_script_fails(tmp_path: Path) -> None:
    dist = make_dist(tmp_path)
    rewrite_wheel(dist, drop="mailferret-1.2.3.dist-info/entry_points.txt")
    assert any("console script" in e for e in check_dist.check(dist_repo(tmp_path), dist, VERSION))


def test_version_must_equal_pyproject(tmp_path: Path) -> None:
    errors = check_dist.check(dist_repo(tmp_path), make_dist(tmp_path), "9.9.9")
    assert errors == ["version 9.9.9 != pyproject version 1.2.3"]


# --- audit_constraints ---------------------------------------------------------------------


def test_every_pin_with_its_marker_reaches_the_audit_script() -> None:
    text = (REPO / "plugin" / "constraints.txt").read_text(encoding="utf-8")
    pins = audit_constraints.pins(text)
    assert any("sys_platform == 'win32'" in p for p in pins)
    names = {p.split("==")[0] for p in pins}
    assert "mailferret" not in names
    script = audit_constraints.script(">=3.13", pins)
    assert script.startswith('# /// script\n# requires-python = ">=3.13"\n')
    assert all(json.dumps(p) in script for p in pins)
    assert len(names) == len(pins)


@pytest.mark.parametrize("line", ["click>=8", "click", "click==1.0 --hash=sha256:abc", "-e ."])
def test_unpinned_requirements_are_refused(line: str) -> None:
    with pytest.raises(audit_constraints.CannotAudit):
        audit_constraints.pins(f"{line}\n")


def test_an_empty_file_is_refused() -> None:
    with pytest.raises(audit_constraints.CannotAudit):
        audit_constraints.pins("# only a comment\n    # via x\n")


CLEAN = "Found no known vulnerabilities and no adverse project statuses in 1 package\n"
FOUND = "Found 1 known vulnerability and no adverse project statuses in 1 package\n"
ADVERSE = "Found no known vulnerabilities and 1 adverse project status in 1 package\n"


class FakeRun:
    def __init__(self, code: int, stderr: str = "") -> None:
        self.code = code
        self.stderr = stderr
        self.argv: list[str] = []
        self.env: dict[str, str] = {}
        self.cwd = ""
        self.script = ""

    def __call__(self, argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        self.argv, self.env, self.cwd = argv, kwargs["env"], str(kwargs["cwd"])
        self.script = (Path(self.cwd) / argv[4]).read_text(encoding="utf-8")
        return subprocess.CompletedProcess(argv, self.code, "", self.stderr)


def write_constraints(tmp_path: Path) -> Path:
    constraints = tmp_path / "constraints.txt"
    constraints.write_text("click==8.5.1\n    # via mailferret\n", encoding="utf-8")
    return constraints


@pytest.mark.parametrize(
    ("code", "stderr", "expected"),
    [
        (0, CLEAN, 0),
        (1, FOUND, 1),
        (1, ADVERSE, 1),
        (1, "\x1b[1mFound\x1b[0m 1 known vulnerability and no adverse project statuses", 1),
        (1, "\x1b[1mFound 1 known vulnerability and no adverse project statuses\x1b[0m", 1),
        (1, "", None),
        (1, CLEAN, None),
        (1, "error: No solution found when resolving dependencies\n", None),
        (2, "error: error sending request for url (https://api.osv.dev/v1/querybatch)\n", None),
        (2, FOUND, None),
        (101, "", None),
    ],
)
def test_only_a_reported_finding_fails_the_audit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, code: int, stderr: str, expected: int | None
) -> None:
    fake = FakeRun(code, stderr)
    monkeypatch.setattr(audit_constraints.shutil, "which", lambda _: "/bin/uv")
    monkeypatch.setattr(audit_constraints.subprocess, "run", fake)
    monkeypatch.setenv("UV_LOCKED", "1")
    constraints = write_constraints(tmp_path)
    if expected is None:
        with pytest.raises(audit_constraints.CannotAudit, match=f"exited {code}"):
            audit_constraints.audit(constraints, ">=3.13")
        assert audit_constraints.main([str(constraints)]) == 2
        return
    assert audit_constraints.audit(constraints, ">=3.13") == expected
    assert fake.argv[1:4] == ["--no-config", "audit", "--script"]
    assert "UV_LOCKED" not in fake.env
    assert fake.env["NO_COLOR"] == "1"
    assert '"click==8.5.1"' in fake.script
    assert Path(fake.cwd) != REPO


def fake_uv(tmp_path: Path, code: int, stderr: str) -> Path:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    uv = bindir / "uv"
    uv.write_text(
        f"#!/bin/sh\nprintf '%s' '{stderr}' >&2\nexit {code}\n",
        encoding="utf-8",
    )
    uv.chmod(0o755)
    return bindir


@pytest.mark.skipif(sys.platform == "win32", reason="the stub is a shell script")
@pytest.mark.parametrize(
    ("code", "stderr", "expected"),
    [(0, CLEAN, 0), (1, FOUND, 1), (2, "error: network down\n", 2), (1, "error: no solution\n", 2)],
)
def test_the_audit_cli_distinguishes_a_finding_from_a_tool_error(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    code: int,
    stderr: str,
    expected: int,
) -> None:
    monkeypatch.setenv("PATH", str(fake_uv(tmp_path, code, stderr.strip())))
    assert audit_constraints.main([str(write_constraints(tmp_path))]) == expected
    captured = capsys.readouterr().err
    assert stderr.strip() in captured
    assert ("cannot audit" in captured) == (expected == 2)


@pytest.mark.parametrize(
    "text",
    [
        "click==8.5.1\n",
        "click==8.5.1 # via mailferret\n",
        "click==8.5.1\t#via\n",
        "    click==8.5.1\n",
        "\tclick==8.5.1  # indented\n",
        "click==8.5.1 ; sys_platform == 'win32'  # marker\n",
        "\n   \n# c\n  # c\n\t# c\nclick==8.5.1\n",
    ],
)
def test_pins_skip_only_blank_lines_and_comments(text: str) -> None:
    assert [p.split(";")[0].strip() for p in audit_constraints.pins(text)] == ["click==8.5.1"]


def test_an_indented_pin_is_parsed_not_skipped() -> None:
    assert audit_constraints.pins("  click==8.5.1\n") == ["click==8.5.1"]
    with pytest.raises(audit_constraints.CannotAudit, match="not an exact pin"):
        audit_constraints.pins("click==8.5.1\n    click>=8\n")


@pytest.mark.parametrize(
    "line", ["click==8.5.1#x y", "click==8.5.1 trailing", "==1.0 # c", "click # c"]
)
def test_an_unparseable_line_still_cannot_be_audited(line: str) -> None:
    with pytest.raises(audit_constraints.CannotAudit):
        audit_constraints.pins(f"{line}\n")


def test_a_missing_uv_cannot_audit(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(audit_constraints.shutil, "which", lambda _: None)
    constraints = tmp_path / "constraints.txt"
    constraints.write_text("click==8.5.1\n", encoding="utf-8")
    assert audit_constraints.main([str(constraints)]) == 2


# --- launch_smoke --------------------------------------------------------------------------


def test_launch_args_are_the_a9_2_launch_with_version(tmp_path: Path) -> None:
    constraints = tmp_path / "constraints.txt"
    version = json.loads((REPO / "plugin/.claude-plugin/plugin.json").read_text("utf-8"))["version"]
    args = launch_smoke.launch_args(REPO, version, constraints, None)
    mcp = json.loads((REPO / "plugin/.mcp.json").read_text("utf-8"))["mcpServers"]["mailferret"]
    shipped = [a.replace("${CLAUDE_PLUGIN_ROOT}", str(tmp_path)) for a in mcp["args"]]
    python = args.index("--python") + 1
    assert re.fullmatch(r">=3\.\d+,<3\.\d+", args[python])
    shipped[python] = args[python]  # the range follows the working tree, the shipped file the tag
    assert args == [*shipped[:-1], "--version"]


def test_wheel_replaces_only_the_from_pin(tmp_path: Path) -> None:
    wheel = tmp_path / "mailferret-0.1.0-py3-none-any.whl"
    args = launch_smoke.launch_args(REPO, "0.1.0", tmp_path / "constraints.txt", wheel)
    assert args[args.index("--from") + 1] == str(wheel.resolve())
    assert "mailferret==0.1.0" not in args


def fake_uvx(bin_dir: Path, stdout: str, code: int = 0) -> Path:
    bin_dir.mkdir()
    record = bin_dir / "argv.json"
    script = bin_dir / "uvx"
    script.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        "seen = {'argv': sys.argv[1:], 'cwd': os.getcwd(), 'env': dict(os.environ)}\n"
        f"json.dump(seen, open({str(record)!r}, 'w'))\n"
        f"print({stdout!r})\n"
        f"sys.exit({code})\n",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return record


def run_smoke(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stdout: str, code: int = 0
) -> tuple[int, Any]:
    record = fake_uvx(tmp_path / "bin", stdout, code)
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("UV_LOCKED", "1")
    monkeypatch.setenv("UV_PYTHON_DOWNLOADS", "never")
    constraints = tmp_path / "constraints.txt"
    constraints.write_text("click==8.5.1\n", encoding="utf-8")
    status = launch_smoke.main(
        ["--repo", str(REPO), "run", "--version", "0.1.0", "--constraints", str(constraints)]
    )
    return status, (json.loads(record.read_text("utf-8")) if record.exists() else None)


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in uvx is a POSIX script")
def test_smoke_spawns_the_range_unquoted_in_a_clean_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    status, seen = run_smoke(tmp_path, monkeypatch, "mailferret, version 0.1.0")
    assert status == 0
    python = seen["argv"][seen["argv"].index("--python") + 1]
    assert python.startswith(">=3.") and "<3." in python and "," in python
    assert seen["argv"][-1] == "--version"
    assert "UV_LOCKED" not in seen["env"]
    assert seen["env"]["UV_PYTHON_DOWNLOADS"] == "never"
    assert seen["env"]["UV_CACHE_DIR"]
    assert Path(seen["cwd"]).resolve() != REPO


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in uvx is a POSIX script")
@pytest.mark.parametrize(
    ("stdout", "code"), [("mailferret, version 0.1.1", 0), ("mailferret, version 0.1.0", 3)]
)
def test_smoke_fails_on_the_wrong_version_or_a_failed_launch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stdout: str, code: int
) -> None:
    assert run_smoke(tmp_path, monkeypatch, stdout, code)[0] == 1


def test_smoke_needs_a_constraints_file_by_that_name(tmp_path: Path) -> None:
    other = tmp_path / "other.txt"
    other.write_text("click==8.5.1\n", encoding="utf-8")
    assert (
        launch_smoke.main(
            ["--repo", str(REPO), "run", "--version", "0.1.0", "--constraints", str(other)]
        )
        == 2
    )


def stand_in_uv(bin_dir: Path, version: str, interpreter: str) -> None:
    bin_dir.mkdir(exist_ok=True)
    script = bin_dir / "uv"
    script.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        f"open({str(bin_dir / 'uv.log')!r}, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
        f"print({f'uv {version}'!r} if sys.argv[1:] == ['--no-config', '--version'] "
        f"else {interpreter!r})\n",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in uv is a POSIX script")
@pytest.mark.parametrize(
    ("flag", "value", "code"),
    [
        ("--expect-uv", "0.6.5", 2),
        ("--expect-uv", "9.9.9", 0),
        ("--expect-minor", "99", 2),
        ("--expect-minor", str(sys.version_info[1]), 0),
    ],
)
def test_the_floor_assertions_stop_a_run_on_the_wrong_uv_or_interpreter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, flag: str, value: str, code: int
) -> None:
    if sysconfig.get_config_var("Py_GIL_DISABLED"):
        pytest.skip("the stand-in interpreter is free-threaded")
    stand_in_uv(tmp_path / "bin", "9.9.9", sys.executable)
    record = fake_uvx(tmp_path / "bin2", "mailferret, version 0.1.0")
    monkeypatch.setenv(
        "PATH", os.pathsep.join([str(tmp_path / "bin"), str(record.parent), os.environ["PATH"]])
    )
    constraints = tmp_path / "constraints.txt"
    constraints.write_text("click==8.5.1\n", encoding="utf-8")
    argv = ["--repo", str(REPO), "run", "--version", "0.1.0", "--constraints", str(constraints)]
    assert launch_smoke.main([*argv, flag, value]) == code
    assert record.exists() == (code == 0)
    calls = [json.loads(line) for line in (tmp_path / "bin" / "uv.log").read_text().splitlines()]
    assert calls and all(call[0] == "--no-config" for call in calls)
    if flag == "--expect-minor":
        assert calls[-1][:3] == ["--no-config", "python", "find"]


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in uvx is a POSIX script")
def test_the_smoke_runner_ignores_user_uv_config_but_compares_the_plugins_own_args(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    status, seen = run_smoke(tmp_path, monkeypatch, "mailferret, version 0.1.0")
    assert status == 0
    assert seen["argv"][0] == "--no-config"
    constraints = tmp_path / "constraints.txt"
    assert seen["argv"][1:] == launch_smoke.launch_args(REPO, "0.1.0", constraints, None)
    assert "--no-config" not in launch_smoke.launch_args(REPO, "0.1.0", constraints, None)
