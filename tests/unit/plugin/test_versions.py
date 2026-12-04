"""scripts/plugin_versions.py on throwaway repos built from the plugin and lock (T-13)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.unit.plugin.support import load_script

pv = load_script("plugin_versions")
REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "scripts" / "plugin_versions.py"
VERSION = json.loads((REPO / "plugin/.claude-plugin/plugin.json").read_text("utf-8"))["version"]
NEXT = ".".join([VERSION.split(".")[0], str(int(VERSION.split(".")[1]) + 1), "0"])
LOCK_ENTRY = 'name = "annotated-types"\nversion = "'


class Case:
    def __init__(self, root: Path) -> None:
        gitconfig = root / "gitconfig"
        gitconfig.write_text("[user]\n\tname = Test\n\temail = test@example.com\n")
        self.env = {
            **{k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "UV_"))},
            "GIT_CONFIG_GLOBAL": str(gitconfig),
            "GIT_CONFIG_NOSYSTEM": "1",
        }
        self.repo = root / "repo"
        self.repo.mkdir()
        shutil.copytree(REPO / "plugin", self.repo / "plugin")
        for name in ("pyproject.toml", "uv.lock", ".github/workflows/ci.yml"):
            self.path(name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(REPO / name, self.path(name))
        marketplace = self.path(".claude-plugin/marketplace.json")
        marketplace.parent.mkdir()
        marketplace.write_text('{"name": "mailferret", "plugins": []}\n')
        self.git("init", "-q", "-b", "main")
        assert self.script("generate").returncode == 0
        self.commit()

    def git(self, *args: str, cwd: Path | None = None) -> str:
        return subprocess.run(  # noqa: S603
            ["git", "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false", *args],  # noqa: S607
            cwd=cwd or self.repo,
            env=self.env,
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
        ).stdout

    def commit(self) -> None:
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", "c")

    def path(self, rel: str) -> Path:
        return self.repo / rel

    def edit(self, rel: str, old: str, new: str) -> None:
        text = self.path(rel).read_text(encoding="utf-8")
        assert old in text
        self.path(rel).write_text(text.replace(old, new), encoding="utf-8", newline="\n")

    def set_version(self, version: str) -> None:
        self.edit("plugin/.claude-plugin/plugin.json", f'"{VERSION}"', f'"{version}"')
        self.edit("plugin/.mcp.json", f"mailferret=={VERSION}", f"mailferret=={version}")

    def bump_lock(self) -> None:
        text = self.path("uv.lock").read_text(encoding="utf-8")
        start = text.index(LOCK_ENTRY)
        end = text.index("[[package]]", start)
        version = text[start + len(LOCK_ENTRY) : text.index('"', start + len(LOCK_ENTRY))]
        block = text[start:end].replace(version, "99.0.0")
        self.path("uv.lock").write_text(
            text[:start] + block + text[end:], encoding="utf-8", newline="\n"
        )

    def script(
        self, command: str, repo: Path | None = None, *extra: str
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # noqa: S603
            [sys.executable, str(SCRIPT), command, "--repo", str(repo or self.repo), *extra],
            env=self.env,
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )

    def assert_fails(self, needle: str, code: int = 1) -> None:
        res = self.script("check")
        assert res.returncode == code, res.stdout + res.stderr
        assert needle in res.stderr


@pytest.fixture
def case(tmp_path: Path) -> Case:
    return Case(tmp_path)


def test_repo_version_set_passes_pre_release(case: Case) -> None:
    res = case.script("check")
    assert res.returncode == 0, res.stderr
    assert "working-tree uv.lock (pre-release" in res.stdout


def test_generate_restores_stale_constraints(case: Case) -> None:
    generated = case.path("plugin/constraints.txt").read_bytes()
    case.path("plugin/constraints.txt").write_text("click==1.0\n")
    case.assert_fails("constraints.txt differs")
    assert case.script("generate").returncode == 0
    assert case.script("check").returncode == 0
    assert case.path("plugin/constraints.txt").read_bytes() == generated


def test_constraints_follow_the_working_tree_lock_pre_release(case: Case) -> None:
    case.bump_lock()
    case.assert_fails("constraints.txt differs from the export of the working-tree")


PACKAGED = "src/mailferret/registration/constraints.txt"


def test_packaged_constraints_must_match_the_lock(case: Case) -> None:
    generated = case.path(PACKAGED).read_bytes()
    assert generated == case.path("plugin/constraints.txt").read_bytes()
    case.path(PACKAGED).write_text("click==1.0\n")
    case.assert_fails(f"{PACKAGED} differs from the export of the working-tree")
    assert case.script("generate").returncode == 0
    assert case.path(PACKAGED).read_bytes() == generated
    case.path(PACKAGED).unlink()
    case.assert_fails(PACKAGED)


def test_packaged_constraints_follow_the_working_tree_lock_when_tagged(case: Case) -> None:
    case.git("tag", f"v{VERSION}")
    case.edit(
        ".claude-plugin/marketplace.json",
        '"plugins": []',
        '"plugins": [{"name": "mailferret", "source": "./plugin"}]',
    )
    case.bump_lock()
    case.commit()
    case.assert_fails(f"{PACKAGED} differs")
    assert case.script("generate").returncode == 0
    assert b"99.0.0" in case.path(PACKAGED).read_bytes()
    assert b"99.0.0" not in case.path("plugin/constraints.txt").read_bytes()


def test_missing_constraints_fail(case: Case) -> None:
    case.path("plugin/constraints.txt").unlink()
    case.assert_fails("constraints.txt differs")


def test_plugin_json_and_mcp_pin_must_agree(case: Case) -> None:
    case.edit("plugin/.mcp.json", f"mailferret=={VERSION}", "mailferret==0.0.9")
    case.assert_fails("plugin/.mcp.json: pin mailferret==0.0.9")


def test_every_pin_under_plugin_is_checked(case: Case) -> None:
    skill = case.path("plugin/skills/doctor/SKILL.md")
    skill.parent.mkdir(parents=True, exist_ok=True)
    skill.write_text("Bash(uvx --from mailferret==0.0.9 mailferret --version)\n")
    case.assert_fails("plugin/skills/doctor/SKILL.md: pin mailferret==0.0.9")


@pytest.mark.parametrize("pin", ["mailferret>=", "mailferret ~= ", "mailferret==="])
def test_inexact_pins_fail(case: Case, pin: str) -> None:
    case.edit("plugin/.mcp.json", "mailferret==", pin)
    case.assert_fails("plugin/.mcp.json: pin mailferret")


@pytest.mark.parametrize(
    "spelling",
    [
        "Mailferret==0.0.9",
        "MAILFERRET == 0.0.9",
        "mailferret[cli]==0.0.9",
        "mailferret @ https://example.com/mailferret.whl",
        "mailferret@git+https://example.com/mailferret",
        "mailferret@0.0.9",
        "mailferret@latest",
        "mailferret@example",
    ],
)
def test_every_pin_spelling_is_checked(case: Case, spelling: str) -> None:
    case.path("plugin/README.md").write_text(f"uvx --from {spelling} mailferret serve\n")
    case.assert_fails("plugin/README.md: pin ")


def test_uvx_at_version_and_plugin_id_pass(case: Case) -> None:
    case.path("plugin/README.md").write_text(
        f"uvx mailferret@{VERSION} --version\nclaude plugin disable mailferret@mailferret\n"
    )
    res = case.script("check")
    assert res.returncode == 0, res.stderr


def test_generated_constraints_exclude_dev_dependencies_and_the_project(case: Case) -> None:
    text = case.path("plugin/constraints.txt").read_text(encoding="utf-8")
    names = {line.split("==")[0] for line in text.splitlines() if line[:1].isalnum()}
    assert {"pytest", "ruff", "mypy", "hypothesis", "mailferret"}.isdisjoint(names)


def test_generated_constraints_carry_no_hashes(case: Case) -> None:
    assert "--hash" not in case.path("plugin/constraints.txt").read_text(encoding="utf-8")


def test_mcp_json_without_pin_fails(case: Case) -> None:
    case.edit("plugin/.mcp.json", f"mailferret=={VERSION}", "mailferret")
    case.assert_fails("plugin/.mcp.json: no mailferret pin")


def test_plugin_ahead_of_pyproject_fails(case: Case) -> None:
    case.set_version("99.0.0")
    case.assert_fails("> pyproject version")


@pytest.mark.parametrize("version", ["0.1", "0.1.0rc1", "01.0.0", "0.1.0 "])
def test_non_release_versions_cannot_be_checked(case: Case, version: str) -> None:
    case.set_version(version)
    case.assert_fails("is not X.Y.Z", code=2)


def test_marketplace_entry_before_first_release_fails(case: Case) -> None:
    case.edit(
        ".claude-plugin/marketplace.json",
        '"plugins": []',
        '"plugins": [{"name": "mailferret", "source": "./plugin"}]',
    )
    case.assert_fails("lists a plugin before the first release")


def test_tagged_release_uses_the_tag_lock(case: Case) -> None:
    case.git("tag", f"v{VERSION}")
    case.edit(
        ".claude-plugin/marketplace.json",
        '"plugins": []',
        '"plugins": [{"name": "mailferret", "source": "./plugin"}]',
    )
    case.bump_lock()
    case.commit()
    assert case.script("generate").returncode == 0
    res = case.script("check")
    assert res.returncode == 0, res.stderr
    assert f"lock source: tag v{VERSION}" in res.stdout
    assert case.git("status", "--porcelain", "plugin") == ""


def test_tagged_release_rejects_constraints_from_a_later_lock(case: Case) -> None:
    case.bump_lock()
    case.commit()
    assert case.script("generate").returncode == 0
    case.git("tag", f"v{VERSION}", "HEAD~1")
    case.assert_fails(f"differs from the export of the tag v{VERSION}")


def test_missing_tag_when_releases_exist_fails(case: Case) -> None:
    case.git("tag", "v0.0.1")
    case.assert_fails(f"tag v{VERSION} not found", code=2)


def test_shallow_clone_fails(case: Case, tmp_path: Path) -> None:
    case.commit()
    shallow = tmp_path / "shallow"
    case.git("clone", "-q", "--depth", "1", case.repo.as_uri(), str(shallow), cwd=tmp_path)
    res = case.script("check", repo=shallow)
    assert res.returncode == 2
    assert "shallow clone" in res.stderr


MATRIX = 'python: ["3.13", "3.14", "3.15"]'


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ('"--no-build",', ""),
        ('"--python",\n        ">=3.13,<3.16",', ""),
        (">=3.13,<3.16", ">=3.13,<3.17"),
        (">=3.13,<3.16", ">=3.12,<3.16"),
        (">=3.13,<3.16", ">=3.13"),
        ('"uvx"', '"uv"'),
        ('"serve"', '"serve", "--debug"'),
    ],
)
def test_launch_args_are_the_a9_2_form(case: Case, old: str, new: str) -> None:
    case.edit("plugin/.mcp.json", old, new)
    case.assert_fails("plugin/.mcp.json: launch")


def test_cap_follows_the_newest_ci_minor(case: Case) -> None:
    case.edit(".github/workflows/ci.yml", MATRIX, 'python: ["3.13", "3.14", "3.15", "3.16"]')
    case.assert_fails(">=3.13,<3.17")
    case.edit("plugin/.mcp.json", ">=3.13,<3.16", ">=3.13,<3.17")
    case.edit("plugin/skills/doctor/SKILL.md", ">=3.13,<3.16", ">=3.13,<3.17")
    assert case.script("check").returncode == 0


SKILL = "plugin/skills/doctor/SKILL.md"
CAP_MATRIX = 'python: ["3.13", "3.14", "3.15", "3.16"]'


def test_cap_change_fails_both_the_launch_and_the_doctor_skill(case: Case) -> None:
    case.edit(".github/workflows/ci.yml", MATRIX, CAP_MATRIX)
    res = case.script("check")
    assert res.returncode == 1
    assert "plugin/.mcp.json: launch" in res.stderr
    assert f"{SKILL}: --python range" in res.stderr
    case.edit("plugin/.mcp.json", ">=3.13,<3.16", ">=3.13,<3.17")
    case.assert_fails(f"{SKILL}: --python range")
    case.edit(SKILL, ">=3.13,<3.16", ">=3.13,<3.17")
    checked = case.script("check")
    assert checked.returncode == 0, checked.stderr


def test_skill_range_diverging_from_the_launch_fails(case: Case) -> None:
    case.edit(SKILL, ">=3.13,<3.16", ">=3.13,<3.15")
    case.assert_fails(f"{SKILL}: --python range")


LAUNCH = '--python ">=3.13,<3.16"'


@pytest.mark.parametrize(
    "form",
    [
        '--python ">=3.12,<3.16"',
        "--python '>=3.12,<3.16'",
        "--python >=3.13",
        '--python ">=3.13"',
        '--python=">=3.12,<3.16"',
        "--python=>=3.12,<3.16",
        "--python 3.12",
        "--python <3.15",
        '--python \\\n  ">=3.12,<3.16"',
        '--python\n">=3.12,<3.16"',
        '"--python", ">=3.12,<3.14"',
        '"--python",\n  ">=3.12,<3.14"',
        '--python ">=3.13,<3.16',
        "--python $RANGE",
        '--python ""',
    ],
)
def test_skill_launch_string_forms_fail_closed(case: Case, form: str) -> None:
    case.edit(SKILL, LAUNCH, form)
    case.assert_fails(f"{SKILL}: --python range")


@pytest.mark.parametrize(
    "form",
    [
        "--python >=3.13,<3.16",
        "--python '>=3.13,<3.16'",
        '--python=">=3.13,<3.16"',
        '--python \\\n  ">=3.13,<3.16"',
        '"--python", ">=3.13,<3.16"',
        "Run it with --python >=3.13,<3.16.",
    ],
)
def test_skill_launch_string_forms_with_the_expected_range_pass(case: Case, form: str) -> None:
    case.edit(SKILL, LAUNCH, form)
    checked = case.script("check")
    assert checked.returncode == 0, checked.stderr


def test_prose_naming_the_python_flag_is_not_checked(case: Case) -> None:
    skill = case.path(SKILL)
    skill.write_text(
        skill.read_text(encoding="utf-8")
        + "\nThe `--python` range is quoted; `--python` alone, --python x, --python.\n"
        + "--python\nnext\n",
        encoding="utf-8",
        newline="\n",
    )
    checked = case.script("check")
    assert checked.returncode == 0, checked.stderr


def test_unreadable_plugin_file_cannot_be_checked(case: Case) -> None:
    case.path("plugin/skills/doctor/blob.bin").write_bytes(b"\xff\xfe\x00")
    case.assert_fails("unreadable", code=2)


def test_ci_matrix_must_cover_every_minor(case: Case) -> None:
    case.edit(".github/workflows/ci.yml", MATRIX, 'python: ["3.13", "3.15"]')
    case.assert_fails("skip a minor")


@pytest.mark.parametrize(("leg", "code"), [("3.15t", 0), ("3.16t", 2), ("3.16", 2)])
def test_free_threaded_leg_is_not_a_new_minor(case: Case, leg: str, code: int) -> None:
    include = (
        f'{MATRIX}\n        include:\n          - os: ubuntu-latest\n            python: "{leg}"'
    )
    case.edit(".github/workflows/ci.yml", MATRIX, include)
    res = case.script("check")
    assert res.returncode == code, res.stdout + res.stderr


@pytest.mark.parametrize(
    "matrix",
    ['python: ["3.13", "3.14", "3.x"]', "python: [3.13, 3.14, 3.15]x", "pythons: []"],
)
def test_unparseable_ci_matrix_cannot_be_checked(case: Case, matrix: str) -> None:
    case.edit(".github/workflows/ci.yml", MATRIX, matrix)
    res = case.script("check")
    assert res.returncode == 2, res.stdout + res.stderr
    assert "ci.yml" in res.stderr


def test_floor_comes_from_requires_python(case: Case) -> None:
    case.edit("pyproject.toml", 'requires-python = ">=3.13"', 'requires-python = ">=3.13,<4"')
    case.assert_fails("requires-python", code=2)


def test_tagged_release_takes_the_matrix_from_the_tag(case: Case) -> None:
    case.git("tag", f"v{VERSION}")
    case.edit(".github/workflows/ci.yml", MATRIX, 'python: ["3.13", "3.14", "3.15", "3.16"]')
    case.commit()
    res = case.script("check")
    assert res.returncode == 0, res.stderr


def test_floor_follows_requires_python(case: Case) -> None:
    case.edit("pyproject.toml", 'requires-python = ">=3.13"', 'requires-python = ">=3.14"')
    case.edit(".github/workflows/ci.yml", MATRIX, 'python: ["3.14", "3.15"]')
    case.assert_fails(">=3.14,<3.16")
    case.edit("plugin/.mcp.json", ">=3.13,<3.16", ">=3.14,<3.16")
    case.edit("plugin/skills/doctor/SKILL.md", ">=3.13,<3.16", ">=3.14,<3.16")
    res = case.script("check")
    assert res.returncode == 0, res.stderr


@pytest.mark.parametrize(
    ("matrix", "message"),
    [
        (f'{MATRIX}\n        python2: x\n        python: ["3.13"]', "has 2 `python: [...]` lists"),
        (f"{MATRIX} # newest", "trailing comment"),
        ('python:\n          - "3.13"', "multi-line"),
        (f'{MATRIX}\n        exclude:\n          - python: "3.13"', "`exclude:`"),
        ('python: ["3.13", "3.14",', "not a one-line"),
    ],
)
def test_ci_matrix_constructs_fail_by_name(case: Case, matrix: str, message: str) -> None:
    case.edit(".github/workflows/ci.yml", MATRIX, matrix)
    case.assert_fails(message, code=2)


def test_the_from_argument_carries_the_pin(case: Case) -> None:
    case.edit(
        "plugin/.mcp.json",
        f'"--from",\n        "mailferret=={VERSION}",\n        "mailferret",',
        f'"--from",\n        "mailferret",\n        "mailferret=={VERSION}",',
    )
    case.assert_fails("plugin/.mcp.json: launch")


OS_AXIS = "os: [ubuntu-latest, windows-latest, macos-latest]"


@pytest.mark.parametrize("family", ["ubuntu", "windows", "macos"])
def test_the_os_axis_must_cover_every_platform_family(case: Case, family: str) -> None:
    kept = [o for o in ("ubuntu", "windows", "macos") if o != family]
    case.edit(
        ".github/workflows/ci.yml", OS_AXIS, f"os: [{', '.join(k + '-latest' for k in kept)}]"
    )
    case.assert_fails(f"has no {family} runner")


@pytest.mark.parametrize(
    ("axis", "message"),
    [
        (f"{OS_AXIS}\n        os: [ubuntu-latest]", "has 2 `os: [...]` lists"),
        (f"{OS_AXIS} # all", "`os:` line has a trailing comment"),
        ("os:\n          - ubuntu-latest", "`os:` list is multi-line"),
        ("os: [ubuntu-latest, windows-latest", "`os:` list is not a one-line"),
    ],
)
def test_os_axis_constructs_fail_by_name(case: Case, axis: str, message: str) -> None:
    case.edit(".github/workflows/ci.yml", OS_AXIS, axis)
    case.assert_fails(message, code=2)


@pytest.mark.parametrize(
    "include",
    [
        '        include: [{os: ubuntu-latest, python: "3.16"}]',
        '        include:\n          - {os: ubuntu-latest, python: "3.16"}',
        "        include: ${{ fromJSON(vars.LEGS) }}",
    ],
)
def test_flow_style_include_fails_by_name(case: Case, include: str) -> None:
    case.edit(".github/workflows/ci.yml", MATRIX, f"{MATRIX}\n{include}")
    res = case.script("check")
    assert res.returncode == 2, res.stdout + res.stderr
    assert "flow-style" in res.stderr


def test_flow_style_exclude_fails_by_name(case: Case) -> None:
    case.edit(".github/workflows/ci.yml", MATRIX, f"{MATRIX}\n        exclude: [{{os: x}}]")
    case.assert_fails("`exclude:`", code=2)


# The post-release bump: `generate --version` retargets the whole plugin version set.


def release_2(case: Case) -> None:
    """Tag the next release: bumped project, a 3.16 matrix leg, a changed lock."""
    pyproject = case.path("pyproject.toml")
    pyproject.write_text(
        re.sub(r'(?m)^version = ".*"$', f'version = "{NEXT}"', pyproject.read_text("utf-8")),
        encoding="utf-8",
        newline="\n",
    )
    case.edit(".github/workflows/ci.yml", MATRIX, 'python: ["3.13", "3.14", "3.15", "3.16"]')
    case.bump_lock()
    case.git("tag", f"v{VERSION}")
    case.commit()
    case.git("tag", f"v{NEXT}")


def test_generate_version_retargets_pins_cap_and_constraints(case: Case) -> None:
    skill = case.path("plugin/skills/doctor/SKILL.md")
    skill.parent.mkdir(parents=True, exist_ok=True)
    skill.write_text(
        f"Bash(uvx --from mailferret=={VERSION} mailferret --version)\n"
        f"uvx mailferret@{VERSION} --version\n"
        "claude plugin disable mailferret@mailferret\n"
    )
    case.commit()
    release_2(case)
    res = case.script("generate", None, "--version", NEXT)
    assert res.returncode == 0, res.stderr
    assert f'"version": "{NEXT}"' in case.path("plugin/.claude-plugin/plugin.json").read_text()
    mcp = case.path("plugin/.mcp.json").read_text()
    assert f"mailferret=={NEXT}" in mcp
    assert ">=3.13,<3.17" in mcp
    text = skill.read_text()
    assert f"mailferret=={NEXT}" in text
    assert f"mailferret@{NEXT}" in text
    assert "mailferret@mailferret" in text
    assert b"annotated-types==99.0.0" in case.path("plugin/constraints.txt").read_bytes()
    checked = case.script("check")
    assert checked.returncode == 0, checked.stderr
    assert f"lock source: tag v{NEXT}" in checked.stdout


def test_generate_version_retargets_the_doctor_skill_range(case: Case) -> None:
    release_2(case)
    res = case.script("generate", None, "--version", NEXT)
    assert res.returncode == 0, res.stderr
    text = case.path(SKILL).read_text(encoding="utf-8")
    assert ">=3.13,<3.17" in text
    assert ">=3.13,<3.16" not in text
    checked = case.script("check")
    assert checked.returncode == 0, checked.stderr


@pytest.mark.parametrize(
    "form",
    [
        "--python >=3.13,<3.16",
        "Run it with --python >=3.13,<3.16.",
        "--python '>=3.13,<3.16'",
        '--python=">=3.13,<3.16"',
        '"--python",\n  ">=3.13,<3.16"',
    ],
)
def test_generate_version_then_check_round_trips_every_form(case: Case, form: str) -> None:
    case.edit(SKILL, LAUNCH, form)
    case.commit()
    release_2(case)
    res = case.script("generate", None, "--version", NEXT)
    assert res.returncode == 0, res.stderr
    text = case.path(SKILL).read_text(encoding="utf-8")
    assert ">=3.13,<3.17" in text
    assert ">=3.13,<3.16" not in text
    checked = case.script("check")
    assert checked.returncode == 0, checked.stderr


def test_generate_version_leaves_a_divergent_range_to_check(case: Case) -> None:
    case.edit(SKILL, LAUNCH, '--python "3.12"')
    case.commit()
    release_2(case)
    assert case.script("generate", None, "--version", NEXT).returncode == 0
    assert '--python "3.12"' in case.path(SKILL).read_text(encoding="utf-8")
    case.assert_fails(f"{SKILL}: --python range")


def test_generate_version_leaves_the_released_plugin_unchanged(case: Case) -> None:
    case.git("tag", f"v{VERSION}")
    res = case.script("generate", None, "--version", VERSION)
    assert res.returncode == 0, res.stderr
    assert case.git("status", "--porcelain") == ""


def test_generate_version_refuses_to_go_back(case: Case) -> None:
    case.git("tag", f"v{VERSION}")
    res = case.script("generate", None, "--version", "0.0.9")
    assert res.returncode == 2
    assert "older than" in res.stderr


def test_generate_version_needs_the_release_tag(case: Case) -> None:
    case.git("tag", f"v{VERSION}")
    res = case.script("generate", None, "--version", NEXT)
    assert res.returncode == 2
    assert f"tag v{NEXT} not found" in res.stderr


def test_check_takes_no_version(case: Case) -> None:
    assert case.script("check", None, "--version", VERSION).returncode == 2


BACKTICK_WRONG = [
    "`--python` `>=3.12,<3.16`",
    "`--python >=3.12,<3.14`",
    "`--python` `3.12`",
    "'--python', '3.12'",
    "'--python', '>=3.12,<3.16'",
    "'--python', '>=3.13,<3.17'",
    "`--python` `>=3.13,<3.16",
    "'--python', '>=3.13,<3.16",
]
BACKTICK_RIGHT = [
    "`--python` `>=3.13,<3.16`",
    "`--python >=3.13,<3.16`",
    "'--python', '>=3.13,<3.16'",
    "Use `--python` `>=3.13,<3.16`, then restart.",
]


@pytest.mark.parametrize("form", BACKTICK_WRONG)
def test_backtick_and_single_quote_launch_forms_fail_closed(case: Case, form: str) -> None:
    case.edit(SKILL, LAUNCH, form)
    case.assert_fails(f"{SKILL}: --python range")


@pytest.mark.parametrize("form", BACKTICK_RIGHT)
def test_backtick_and_single_quote_launch_forms_with_the_expected_range_pass(
    case: Case, form: str
) -> None:
    case.edit(SKILL, LAUNCH, form)
    checked = case.script("check")
    assert checked.returncode == 0, checked.stderr


@pytest.mark.parametrize("form", BACKTICK_RIGHT[:3])
def test_generate_version_retargets_backtick_and_single_quote_forms(case: Case, form: str) -> None:
    case.edit(SKILL, LAUNCH, form)
    case.commit()
    release_2(case)
    res = case.script("generate", None, "--version", NEXT)
    assert res.returncode == 0, res.stderr
    text = case.path(SKILL).read_text(encoding="utf-8")
    assert ">=3.13,<3.17" in text
    assert ">=3.13,<3.16" not in text
    checked = case.script("check")
    assert checked.returncode == 0, checked.stderr


@pytest.mark.parametrize("form", ["`--python` `>=3.13,<3.16", "'--python', '>=3.13,<3.16"])
def test_an_unterminated_quote_is_flagged_and_never_rewritten(case: Case, form: str) -> None:
    case.edit(SKILL, LAUNCH, form)
    case.commit()
    release_2(case)
    assert case.script("generate", None, "--version", NEXT).returncode == 0
    assert form in case.path(SKILL).read_text(encoding="utf-8")
    case.assert_fails(f"{SKILL}: --python range")


def python_arg_values(text: str) -> list[str]:
    return [m["v"] for m in pv.PYTHON_ARG.finditer(text)]


@pytest.mark.parametrize(
    ("text", "values"),
    [
        ("--python >=3.13,<3.16.", [">=3.13,<3.16"]),
        ("--python 3.13;", ["3.13"]),
        ("--python 3.13:,", ["3.13"]),
        ("--python ...", ["."]),
        ("--python ;,", [";"]),
        ("--python .a.", [".a"]),
        ("--python a.b;c)", ["a.b;c"]),
        ("`--python >=3.13,<3.16`", [">=3.13,<3.16"]),
        ("`--python` `a b`", ["a b"]),
        ("'--python', 'x'", ["x"]),
        ("--python )", []),
    ],
)
def test_the_python_arg_value_drops_only_trailing_punctuation(text: str, values: list[str]) -> None:
    assert python_arg_values(text) == values


def best_time(text: str) -> float:
    times = []
    for _ in range(3):
        start = time.perf_counter()
        list(pv.PYTHON_ARG.finditer(text))
        times.append(time.perf_counter() - start)
    return min(times)


ADVERSARIAL = {
    "dots": lambda n: "--python " + "." * n,
    "dots then a letter": lambda n: "--python " + "." * n + "x",
    "semicolons then a letter": lambda n: "--python " + ";" * n + "x",
    "mixed then a letter": lambda n: "--python " + ",.;:" * (n // 4) + "x",
    "mixed": lambda n: "--python " + ",.;:" * (n // 4),
    "spaces": lambda n: "--python" + " " * n,
    "backslashes": lambda n: "--python" + "\\" * n,
    "repeated": lambda n: "--python " * (n // 8),
    "repeated punctuation": lambda n: "--python ...x" * (n // 12),
    "long bare value": lambda n: "--python " + "a" * n + " ",
    "unterminated quote": lambda n: "--python '" + "a" * n,
}


@pytest.mark.parametrize("name", ADVERSARIAL)
def test_the_python_arg_scan_is_linear(name: str) -> None:
    small, large = 2_000, 16_000
    t_small = best_time(ADVERSARIAL[name](small))
    t_large = best_time(ADVERSARIAL[name](large))
    # 8x the input: linear is about 8x; quadratic about 64x. The floor absorbs timer noise.
    assert t_large < 20 * max(t_small, 2e-3), (t_small, t_large)


ESCAPED = '\\"--python\\", \\">=3.13,<3.16\\"'


def test_a_json_escaped_correct_range_passes(case: Case) -> None:
    case.edit(SKILL, LAUNCH, ESCAPED)
    checked = case.script("check")
    assert checked.returncode == 0, checked.stderr


def test_a_json_escaped_wrong_range_is_flagged(case: Case) -> None:
    case.edit(SKILL, LAUNCH, ESCAPED.replace("<3.16", "<3.15"))
    case.assert_fails(f"{SKILL}: --python range")


def test_generate_version_retargets_a_json_escaped_range(case: Case) -> None:
    case.edit(SKILL, LAUNCH, ESCAPED)
    case.commit()
    release_2(case)
    assert case.script("generate", None, "--version", NEXT).returncode == 0
    assert "<3.17" in case.path(SKILL).read_text(encoding="utf-8")
    checked = case.script("check")
    assert checked.returncode == 0, checked.stderr


NESTED = "plugin/skills/doctor/.mcp.json"


def write_nested(case: Case, servers: object) -> None:
    case.path(NESTED).write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")


def test_a_nested_mcp_json_with_the_expected_launch_passes(case: Case) -> None:
    root = json.loads(case.path("plugin/.mcp.json").read_text(encoding="utf-8"))
    write_nested(case, root["mcpServers"])
    checked = case.script("check")
    assert checked.returncode == 0, checked.stderr


def test_a_nested_mcp_json_with_another_launch_is_flagged(case: Case) -> None:
    root = json.loads(case.path("plugin/.mcp.json").read_text(encoding="utf-8"))
    server = root["mcpServers"]["mailferret"]
    server["args"] = [a for a in server["args"] if a != "--no-build"]
    write_nested(case, {"other": server})
    case.assert_fails(f"{NESTED}: launch")


def test_a_nested_mcp_json_that_is_not_parseable_is_flagged(case: Case) -> None:
    case.path(NESTED).write_text("{not json", encoding="utf-8")
    case.assert_fails(f"{NESTED}: unreadable")


@pytest.mark.parametrize(
    "server",
    [
        {"command": "uvx", "args": ["x"]},
        {"command": "uvx", "args": ["other-pkg", "serve"]},
        {"command": "./run.sh"},
    ],
)
@pytest.mark.parametrize("key", ["mailferret", "x"])
def test_every_nested_server_must_be_the_expected_launch(
    case: Case, key: str, server: dict[str, object]
) -> None:
    write_nested(case, {key: server})
    case.assert_fails(f"{NESTED}: launch")


ESCAPED_SPACE = '--python \\">=3.13,<3.16\\"'


def test_a_json_escaped_space_separated_range_passes_and_retargets(case: Case) -> None:
    case.edit(SKILL, LAUNCH, ESCAPED_SPACE)
    checked = case.script("check")
    assert checked.returncode == 0, checked.stderr
    case.commit()
    release_2(case)
    assert case.script("generate", None, "--version", NEXT).returncode == 0
    assert "<3.17" in case.path(SKILL).read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "form",
    [
        '--python \\\\\\">=3.13,<3.15\\\\\\"',
        '--python \\\\">=3.12,<3.16\\\\"',
        '--python\\">=3.12,<3.16\\"',
        "--python\\>=3.12",
    ],
)
def test_json_encoded_launch_forms_with_a_wrong_or_unclosed_range_fail_closed(
    case: Case, form: str
) -> None:
    case.edit(SKILL, LAUNCH, form)
    case.assert_fails(f"{SKILL}: --python range")
