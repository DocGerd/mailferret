"""Line-based checks of the release and CI workflows (A§9.4, T-13); no YAML dependency."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import textwrap
import tomllib
from pathlib import Path
from typing import Any

import pytest

from tests.unit.plugin.support import REPO, load_script

pv = load_script("plugin_versions")

WORKFLOWS = REPO / ".github" / "workflows"
RELEASE = (WORKFLOWS / "release.yml").read_text(encoding="utf-8")
CI = (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")
PINNED = re.compile(r"^\s*(- )?uses: [\w.-]+/[\w./-]+@[0-9a-f]{40} # v\d+(\.\d+)*\s*$")


def jobs(text: str) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    current: list[str] | None = None
    in_jobs = False
    for line in text.splitlines():
        if line == "jobs:":
            in_jobs = True
        elif in_jobs and (m := re.fullmatch(r"  ([\w-]+):", line)):
            current = found.setdefault(m[1], [])
        elif in_jobs and current is not None:
            current.append(line)
    return found


def run_scripts(text: str) -> list[str]:
    """Every `run:` value, inline or block."""
    lines, found, i = text.splitlines(), [], 0
    while i < len(lines):
        m = re.match(r"^(\s*(?:- )?)run:\s*(.*)$", lines[i])
        i += 1
        if not m:
            continue
        body = [m[2]]
        indent = len(m[1])
        while i < len(lines) and (
            not lines[i].strip() or len(lines[i]) - len(lines[i].lstrip()) > indent
        ):
            body.append(lines[i])
            i += 1
        found.append("\n".join(body))
    return found


def needs(job: list[str]) -> set[str]:
    for line in job:
        if m := re.fullmatch(r"    needs: \[?([\w, -]+?)\]?", line):
            return {n.strip() for n in m[1].split(",")}
    return set()


def project_uv() -> str:
    required = tomllib.loads((REPO / "pyproject.toml").read_text("utf-8"))["tool"]["uv"]
    return str(required["required-version"]).removeprefix("==")


@pytest.mark.parametrize("name", ["ci.yml", "release.yml"])
def test_every_action_is_pinned_by_sha_with_a_version_comment(name: str) -> None:
    uses = [
        line
        for line in (WORKFLOWS / name).read_text("utf-8").splitlines()
        if re.match(r"^\s*(- )?uses:", line)
    ]
    assert uses
    assert [line for line in uses if not PINNED.fullmatch(line)] == []


@pytest.mark.parametrize("name", ["ci.yml", "release.yml"])
def test_no_expression_is_interpolated_into_a_script(name: str) -> None:
    for script in run_scripts((WORKFLOWS / name).read_text("utf-8")):
        assert "${{" not in script, script


@pytest.mark.parametrize("name", ["ci.yml", "release.yml"])
def test_checkouts_keep_no_credentials(name: str) -> None:
    lines = (WORKFLOWS / name).read_text("utf-8").splitlines()
    checkouts = [i for i, line in enumerate(lines) if "actions/checkout@" in line]
    assert checkouts
    for i in checkouts:
        assert "persist-credentials: false" in "\n".join(lines[i : i + 6]), lines[i]


def test_release_triggers_on_strict_tags_and_manual_dry_runs_only() -> None:
    head = RELEASE.split("\njobs:")[0]
    assert re.search(r'tags: \["v\[0-9\]\+\.\[0-9\]\+\.\[0-9\]\+"\]', head)
    assert "workflow_dispatch:" in head
    assert not re.search(r"^  (pull_request|pull_request_target|schedule|workflow_run)", head, re.M)
    assert re.search(r"^permissions: \{\}$", head, re.M)


def test_every_release_job_declares_its_own_permissions() -> None:
    for name, job in jobs(RELEASE).items():
        assert "    permissions:" in job, name


def test_only_publish_may_mint_an_id_token_and_only_bump_may_write() -> None:
    for name, job in jobs(RELEASE).items():
        text = "\n".join(job)
        assert ("id-token: write" in text) == (name == "publish"), name
        assert ("contents: write" in text) == (name == "bump"), name
        assert ("pull-requests: write" in text) == (name == "bump"), name
    assert "secrets." not in RELEASE


def test_publishing_is_unreachable_from_a_dry_run() -> None:
    release_jobs = jobs(RELEASE)
    for name in ("publish", "smoke", "attest", "bump"):
        assert "    if: github.event_name == 'push'" in "\n".join(release_jobs[name]) or (
            name == "publish"
            and "github.event_name == 'push' && github.ref_type == 'tag'"
            in "\n".join(release_jobs[name])
        ), name


def test_publish_uses_the_pypi_environment_and_attestations() -> None:
    publish = "\n".join(jobs(RELEASE)["publish"])
    assert "name: pypi" in publish
    assert "gh-action-pypi-publish@" in publish
    assert "attestations: true" in publish
    assert "password" not in publish


def test_job_order_gates_the_bump_on_smoke_and_attestation() -> None:
    release_jobs = jobs(RELEASE)
    assert needs(release_jobs["build"]) == {"verify"}
    assert needs(release_jobs["uv-floor"]) == {"build"}
    assert needs(release_jobs["publish"]) == {"build", "uv-floor"}
    assert needs(release_jobs["smoke"]) == {"publish"}
    assert needs(release_jobs["attest"]) == {"build", "publish"}
    assert needs(release_jobs["bump"]) == {"smoke", "attest"}


def test_publish_ships_the_artifact_built_before_the_smoke() -> None:
    release_jobs = jobs(RELEASE)
    assert "actions/upload-artifact@" in "\n".join(release_jobs["build"])
    assert "actions/download-artifact@" in "\n".join(release_jobs["publish"])
    assert "uv build" not in "\n".join(release_jobs["publish"])


def test_the_attestation_job_checks_the_built_files_against_pypi() -> None:
    attest = "\n".join(jobs(RELEASE)["attest"])
    assert "scripts/pypi_attestation.py" in attest
    assert "--dist dist" in attest
    assert "--environment pypi" in attest


def test_the_build_hands_its_file_digests_to_publish_and_attest() -> None:
    release_jobs = jobs(RELEASE)
    build = "\n".join(release_jobs["build"])
    assert "digests: ${{ steps.digests.outputs.digests }}" in build
    assert "--dist dist --print-digests" in build
    assert '>> "$GITHUB_OUTPUT"' in build
    assert build.index("--print-digests") < build.index("actions/upload-artifact@")
    assert {"build"} <= needs(release_jobs["attest"]) and {"build"} <= needs(
        release_jobs["publish"]
    )


def test_publish_and_attest_compare_the_artifact_to_the_build_digests_first() -> None:
    release_jobs = jobs(RELEASE)
    publish = "\n".join(release_jobs["publish"])
    attest = "\n".join(release_jobs["attest"])
    check = '--dist dist --expect-digests "$EXPECTED_DIGESTS"'
    for job in (publish, attest):
        assert "EXPECTED_DIGESTS: ${{ needs.build.outputs.digests }}" in job
        assert job.index("actions/download-artifact@") < job.index(check)
    assert publish.index(check) < publish.index("gh-action-pypi-publish@")
    assert attest.index(check) < attest.index("--version")
    assert "--dist dist" in attest.split("--version")[1]
    assert "actions/checkout@" in publish
    assert "scripts/pypi_attestation.py" in publish


def test_the_attestation_job_checks_the_marketplace_pin_after_the_release() -> None:
    attest = "\n".join(jobs(RELEASE)["attest"])
    assert attest.index("--version") < attest.index("--marketplace .claude-plugin/marketplace.json")
    assert "--environment pypi" in attest.split("--marketplace")[1]


def test_the_bump_is_rerun_safe() -> None:
    bump = "\n".join(jobs(RELEASE)["bump"])
    assert "plugin already at $version; nothing to bump" in bump
    assert "OWNER: ${{ github.repository_owner }}" in bump
    local = bump.index("commit -m")
    probe = bump.index("git ls-remote --exit-code --heads origin")
    push = bump.index("git push origin")
    listing = bump.index("gh pr list --head")
    create = bump.index("gh pr create")
    assert local < probe < push < listing < create
    assert "-eq 2" in bump[probe:push]
    assert "--state all" in bump[listing:create]
    assert "FETCH_HEAD^{tree}" in bump[probe:push]
    assert "HEAD^{tree}" in bump[probe:push]
    guards = ['.state == \\"OPEN\\"', ".headRefOid", ".headRepositoryOwner.login"]
    guards += ['.baseRefName == \\"main\\"', ".isCrossRepository == false", ".author.login"]
    for guard in guards:
        assert guard in bump[probe:create], guard
    assert "isCrossRepository,author" in bump[listing:create]


BUMP_FILES = ("plugin/x", "src/mailferret/registration/constraints.txt")


class BumpRun:
    """The release workflow's bump step against a local remote and a stub `gh`."""

    def __init__(self, root: Path) -> None:
        self.root = root
        gitconfig = root / "gitconfig"
        gitconfig.write_text("[user]\n\tname = T\n\temail = t@example.com\n", encoding="utf-8")
        self.env = {
            **{k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "GH_"))},
            "GIT_CONFIG_GLOBAL": str(gitconfig),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GITHUB_REF_NAME": "v1.0.0",
            "OWNER": "owner",
            "PATH": f"{root / 'bin'}{os.pathsep}{os.environ['PATH']}",
            "GH_LOG": str(root / "gh.log"),
        }
        (root / "bin").mkdir()
        gh = root / "bin" / "gh"
        gh.write_text(
            "#!/bin/sh\n"
            'case "$1 $2" in\n'
            '  "pr list") while [ "$1" != --jq ]; do shift; done\n'
            '    printf \'%s\' "$GH_PRS" | jq -r "$2";;\n'
            '  "pr create") echo create >> "$GH_LOG";;\n'
            "esac\n",
            encoding="utf-8",
        )
        gh.chmod(0o755)
        self.remote = root / "remote.git"
        self.work = root / "work"
        self.git("init", "-q", "--bare", str(self.remote), cwd=root)
        self.git("init", "-q", "-b", "main", str(self.work), cwd=root)
        for name in BUMP_FILES:
            (self.work / name).parent.mkdir(parents=True, exist_ok=True)
            (self.work / name).write_text("a\n", encoding="utf-8")
        self.git("add", "-A")
        self.git("-c", "commit.gpgsign=false", "commit", "-q", "-m", "init")
        self.git("remote", "add", "origin", str(self.remote))
        self.git("push", "-q", "origin", "main")
        scripts = run_scripts(RELEASE)
        self.script = root / "bump.sh"
        block = next(s for s in scripts if "gh pr create" in s).split("\n", 1)[1]
        self.script.write_text(textwrap.dedent(block), encoding="utf-8")

    def git(self, *args: str, cwd: Path | None = None) -> str:
        return subprocess.run(  # noqa: S603
            ["git", *args],  # noqa: S607
            cwd=cwd or self.work,
            env=self.env,
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
        ).stdout.strip()

    def run(self, prs: list[dict[str, Any]] | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # noqa: S603
            ["sh", "-eu", str(self.script)],  # noqa: S607
            cwd=self.work,
            env={**self.env, "GH_PRS": json.dumps(prs or [])},
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )

    def created(self) -> int:
        log = self.root / "gh.log"
        return len(log.read_text(encoding="utf-8").split()) if log.exists() else 0

    def remote_tip(self) -> str:
        return self.git("rev-parse", BRANCH, cwd=self.remote)

    def next_attempt(self) -> None:
        self.git("switch", "-q", "main")
        self.git("branch", "-q", "-D", BRANCH)
        self.git("reset", "-q", "--hard", "origin/main")
        (self.work / "plugin/x").write_text("b\n", encoding="utf-8")


BRANCH = "release/plugin-1.0.0"


@pytest.fixture
def bump(tmp_path: Path) -> BumpRun:
    if sys.platform == "win32" or shutil.which("jq") is None:
        pytest.skip("needs a POSIX shell and jq")
    run = BumpRun(tmp_path)
    (run.work / "plugin/x").write_text("b\n", encoding="utf-8")
    return run


def pr(tip: str, **changes: Any) -> dict[str, Any]:
    return {
        "number": 7,
        "state": "OPEN",
        "headRefOid": tip,
        "headRepositoryOwner": {"login": "owner"},
        "baseRefName": "main",
        "isCrossRepository": False,
        "author": {"login": "app/github-actions", "is_bot": True},
        **changes,
    }


def test_a_first_run_pushes_the_branch_and_opens_the_pr(bump: BumpRun) -> None:
    res = bump.run()
    assert res.returncode == 0, res.stderr
    assert bump.remote_tip()
    assert bump.created() == 1


def test_a_rerun_after_the_push_reuses_the_branch_and_opens_the_pr(bump: BumpRun) -> None:
    assert bump.run().returncode == 0
    tip = bump.remote_tip()
    bump.next_attempt()
    res = bump.run()
    assert res.returncode == 0, res.stderr
    assert bump.remote_tip() == tip
    assert bump.created() == 2


def test_a_rerun_with_the_open_pr_at_the_verified_tip_does_nothing(bump: BumpRun) -> None:
    assert bump.run().returncode == 0
    tip = bump.remote_tip()
    bump.next_attempt()
    res = bump.run([pr(tip)])
    assert res.returncode == 0, res.stderr
    assert bump.created() == 1


@pytest.mark.parametrize("author", ["app/github-actions", "github-actions[bot]"])
def test_the_actions_bots_open_pr_into_main_counts(bump: BumpRun, author: str) -> None:
    assert bump.run().returncode == 0
    tip = bump.remote_tip()
    bump.next_attempt()
    assert bump.run([pr(tip, author={"login": author})]).returncode == 0
    assert bump.created() == 1


@pytest.mark.parametrize(
    "other",
    [
        {"state": "CLOSED"},
        {"state": "MERGED"},
        {"headRepositoryOwner": {"login": "fork-owner"}},
        {"headRefOid": "0" * 40},
        {"baseRefName": "other"},
        {"isCrossRepository": True},
        {"author": {"login": "someone"}},
        {"author": {"login": "app/other-bot"}},
        {"author": None},
    ],
    ids=lambda o: next(iter(o)) + "=" + str(next(iter(o.values()))),
)
def test_a_closed_foreign_or_stale_pr_does_not_stand_in_for_the_bump(
    bump: BumpRun, other: dict[str, Any]
) -> None:
    assert bump.run().returncode == 0
    tip = bump.remote_tip()
    bump.next_attempt()
    assert bump.run([pr(tip, **other)]).returncode == 0
    assert bump.created() == 2


def test_a_branch_with_other_content_is_never_reused(bump: BumpRun) -> None:
    assert bump.run().returncode == 0
    tip = bump.remote_tip()
    bump.next_attempt()
    (bump.work / "plugin/x").write_text("changed\n", encoding="utf-8")
    res = bump.run([pr(tip)])
    assert res.returncode == 1
    assert "other content" in res.stderr
    assert bump.remote_tip() == tip
    assert bump.created() == 1


def test_an_unreadable_remote_fails_the_bump(bump: BumpRun) -> None:
    bump.git("remote", "set-url", "origin", str(bump.root / "missing.git"))
    res = bump.run()
    assert res.returncode == 1
    assert bump.created() == 0


def test_a_clean_tree_is_a_no_op(bump: BumpRun) -> None:
    bump.git("restore", "plugin/x")
    res = bump.run()
    assert res.returncode == 0
    assert "nothing to bump" in res.stdout
    assert bump.created() == 0


def test_the_bump_job_opens_a_pr_without_a_token_of_its_own() -> None:
    bump = "\n".join(jobs(RELEASE)["bump"])
    assert "generate --version" in bump
    assert "gh pr create" in bump
    assert "github.token" in bump
    assert "push --force" not in bump


def floor_settings(text: str) -> tuple[str, list[str], list[str]]:
    job = "\n".join(jobs(text)["uv-floor"])
    floor = re.search(r'UV_FLOOR: "([0-9.]+)"', job)
    python = re.search(r"python: \[(.*?)\]", job)
    oses = re.search(r"os: \[(.*?)\]", job)
    assert floor and python
    return (
        floor[1],
        [v.strip().strip('"') for v in python[1].split(",")],
        [v.strip() for v in oses[1].split(",")] if oses else ["ubuntu-latest"],
    )


def test_the_floor_smoke_matches_the_test_matrix_in_both_workflows() -> None:
    minors = [f"3.{m}" for m in pv.ci_minors(CI)]
    ci_floor, ci_python, ci_os = floor_settings(CI)
    release_floor, release_python, release_os = floor_settings(RELEASE)
    assert ci_python == release_python == minors
    assert ci_floor == release_floor
    assert ci_os == ["ubuntu-latest"]
    assert release_os == pv.ci_oses(CI)


def test_the_floor_smoke_installs_one_interpreter_and_forbids_downloads() -> None:
    for text in (CI, RELEASE):
        job = "\n".join(jobs(text)["uv-floor"])
        assert "UV_PYTHON_DOWNLOADS: never" in job
        assert "actions/setup-python@" in job
        assert "--expect-minor" in job
        assert "--expect-uv" in job


def pinned_uv_versions(text: str, job: str) -> list[str]:
    return re.findall(r'^\s+version: "([0-9.]+)"', "\n".join(jobs(text)[job]), re.M)


def test_uv_is_pinned_to_the_project_version_where_exports_are_compared() -> None:
    assert pinned_uv_versions(CI, "plugin-versions") == [project_uv()]
    assert pinned_uv_versions(RELEASE, "verify") == [project_uv()]
    assert pinned_uv_versions(RELEASE, "bump") == [project_uv()]


def test_ci_audits_the_shipped_constraints_on_every_run() -> None:
    on = re.search(r"^on:\n((?:  .*\n)+)", CI, re.M)
    assert on
    assert on[1].splitlines() == [
        "  push:",
        "    branches: [main]",
        "  pull_request:",
        "  schedule:",
        '    - cron: "17 5 * * 1"',
    ]
    job = [line for line in jobs(CI)["audit-constraints"] if line.strip()]
    steps = [
        "    steps:",
        "      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1",
        "        with:",
        "          persist-credentials: false",
        "      - uses: astral-sh/setup-uv@1db35dd8eee11c5894872e0b383ae6c406cf738d # v10.4.0",
        "      - run: python3 -I scripts/audit_constraints.py plugin/constraints.txt",
    ]
    assert [line for line in job if not line.lstrip().startswith("#")] == [
        "    runs-on: ubuntu-latest",
        "    timeout-minutes: 10",
        *steps,
    ]


def test_ci_checks_wheel_coverage_on_every_run() -> None:
    job = "\n".join(jobs(CI)["wheel-coverage"])
    assert "scripts/wheel_coverage.py" in job
    assert "if:" not in job


def test_the_claude_cli_pin_names_its_owner() -> None:
    lines = CI.splitlines()
    pin = next(i for i, line in enumerate(lines) if "CLAUDE_PKG:" in line)
    assert any("Owner:" in line for line in lines[pin - 3 : pin])
    assert "DISABLE_AUTOUPDATER" in CI
    assert "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC" in CI


def test_install_smoke_covers_every_os_and_dist_with_read_only_permissions() -> None:
    job = "\n".join(jobs(CI)["install-smoke"])
    axes = {k: re.search(rf"{k}: \[(.*?)\]", job) for k in ("os", "dist")}
    assert axes["os"] and axes["dist"]
    oses = [v.strip() for v in axes["os"][1].split(",")]
    assert {o.split("-")[0] for o in oses} >= {"ubuntu", "windows"}
    assert set(oses) <= set(pv.ci_oses(CI))
    assert [v.strip() for v in axes["dist"][1].split(",")] == ["wheel", "sdist"]
    assert "fail-fast: false" in job
    assert re.search(r"^    timeout-minutes: \d+$", job, re.M)
    assert "permissions:" not in job
    assert "enable-cache: false" in job
    assert "launch_smoke.py constraints" in job
    assert "--constraint" in job
    assert "uv venv --python python " in job
