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
EVALS = (WORKFLOWS / "plugin-evals.yml").read_text(encoding="utf-8")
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


ALL_WORKFLOWS = sorted(p.name for p in (*WORKFLOWS.glob("*.yml"), *WORKFLOWS.glob("*.yaml")))


def test_the_workflow_list_is_not_empty_and_covers_both_extensions() -> None:
    assert {"ci.yml", "release.yml"} <= set(ALL_WORKFLOWS)
    on_disk = sorted(p.name for p in WORKFLOWS.iterdir() if p.suffix in (".yml", ".yaml"))
    assert on_disk == ALL_WORKFLOWS


def test_the_timing_skip_variable_is_set_only_in_the_coverage_job() -> None:
    found = {
        (name, job_name)
        for name in ALL_WORKFLOWS
        for job_name, job in jobs((WORKFLOWS / name).read_text("utf-8")).items()
        if "MAILFERRET_SKIP_TIMING_ASSERTIONS" in "\n".join(job)
    }
    assert found == {("ci.yml", "coverage")}
    raw = sum(
        (WORKFLOWS / n).read_text("utf-8").count("MAILFERRET_SKIP_TIMING_ASSERTIONS")
        for n in ALL_WORKFLOWS
    )
    assert raw == 1


def needs(job: list[str]) -> set[str]:
    for line in job:
        if m := re.fullmatch(r"    needs: \[?([\w, -]+?)\]?", line):
            return {n.strip() for n in m[1].split(",")}
    return set()


def project_uv_floor() -> tuple[int, ...]:
    """`required-version` must be a lower bound only: a newer uv must not block the hooks."""
    required = tomllib.loads((REPO / "pyproject.toml").read_text("utf-8"))["tool"]["uv"][
        "required-version"
    ]
    m = re.fullmatch(r">=(\d+(?:\.\d+)*)", str(required).replace(" ", ""))
    assert m, f"required-version must be a lower bound only: {required!r}"
    return _version(m[1])


def uv_build_range() -> tuple[tuple[int, ...], tuple[int, ...]]:
    """The `uv_build` requirement as (inclusive lower, exclusive upper)."""
    requires = tomllib.loads((REPO / "pyproject.toml").read_text("utf-8"))["build-system"][
        "requires"
    ]
    assert len(requires) == 1, requires
    m = re.fullmatch(r"uv_build>=(\d+(?:\.\d+)*),<(\d+(?:\.\d+)*)", requires[0].replace(" ", ""))
    assert m, f"unsupported uv_build requirement: {requires[0]!r}"
    return _version(m[1]), _version(m[2])


def _version(text: str) -> tuple[int, ...]:
    parts = tuple(int(p) for p in text.split("."))
    return parts + (0,) * (3 - len(parts))


@pytest.mark.parametrize("name", ALL_WORKFLOWS)
def test_every_action_is_pinned_by_sha_with_a_version_comment(name: str) -> None:
    uses = [
        line
        for line in (WORKFLOWS / name).read_text("utf-8").splitlines()
        if re.match(r"^\s*(- )?uses:", line)
    ]
    assert uses
    assert [line for line in uses if not PINNED.fullmatch(line)] == []


@pytest.mark.parametrize("name", ALL_WORKFLOWS)
def test_no_expression_is_interpolated_into_a_script(name: str) -> None:
    for script in run_scripts((WORKFLOWS / name).read_text("utf-8")):
        assert "${{" not in script, script


@pytest.mark.parametrize("name", ALL_WORKFLOWS)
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


def test_only_publish_may_mint_an_id_token_and_only_bump_and_the_release_may_write() -> None:
    for name, job in jobs(RELEASE).items():
        text = "\n".join(job)
        assert ("id-token: write" in text) == (name == "publish"), name
        assert ("contents: write" in text) == (name in ("bump", "github-release")), name
        assert ("pull-requests: write" in text) == (name == "bump"), name
    assert "secrets." not in RELEASE


def test_publishing_is_unreachable_from_a_dry_run() -> None:
    release_jobs = jobs(RELEASE)
    tagged = "    if: github.event_name == 'push' && github.ref_type == 'tag'\n"
    for name in ("publish", "github-release", "smoke", "attest", "bump"):
        text = "\n".join(release_jobs[name]) + "\n"
        if name in ("publish", "github-release"):
            assert tagged in text, name
        else:
            assert "    if: github.event_name == 'push'\n" in text, name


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
    assert needs(release_jobs["github-release"]) == {"build", "publish"}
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


def test_the_github_release_attaches_the_published_files_and_is_rerun_safe() -> None:
    job = "\n".join(jobs(RELEASE)["github-release"])
    assert "contents: write" in job
    assert job.count("permissions:") == 1
    assert "id-token" not in job
    check = '--dist dist --expect-digests "$EXPECTED_DIGESTS"'
    assert job.index("actions/download-artifact@") < job.index(check) < job.index("gh release")
    assert "EXPECTED_DIGESTS: ${{ needs.build.outputs.digests }}" in job
    assert "GH_TOKEN: ${{ github.token }}" in job
    assert "uses: softprops" not in job and "uv build" not in job
    view = job.index('gh release view "$GITHUB_REF_NAME" >/dev/null')
    create = job.index('gh release create "$GITHUB_REF_NAME"')
    upload = job.index("gh release upload")
    assert view < create < upload
    assert "--verify-tag" in job and "--notes-file" in job and "dist/*" in job[create:upload]
    assert "--generate-notes" not in job
    notes = job.index('python3 -I scripts/changelog.py --notes "${GITHUB_REF_NAME#v}"')
    assert view < notes < create
    assert "--clobber" not in job
    assert 'grep -qxF -- "$(basename "$file")"' in job[view:upload]
    assert "--json assets --jq '.assets[].name'" in job[view:upload]


def test_the_github_release_is_verified_against_the_built_digests() -> None:
    job = "\n".join(jobs(RELEASE)["github-release"])
    upload = job.index("gh release upload")
    draft = job.index('gh release view "$GITHUB_REF_NAME" --json isDraft', upload)
    download = job.index('gh release download "$GITHUB_REF_NAME" --dir "$fetched"')
    check = job.index('--dist "$fetched" --expect-digests "$EXPECTED_DIGESTS"')
    assert upload < draft < download < check
    verify = job[job.index("exactly the built files") :]
    assert 'fetched="$(mktemp -d)"' in verify
    assert "EXPECTED_DIGESTS: ${{ needs.build.outputs.digests }}" in verify
    assert (
        "GH_TOKEN: ${{ github.token }}" in verify and "GH_REPO: ${{ github.repository }}" in verify
    )
    assert "run: |" in verify and "python3 -I scripts/pypi_attestation.py" in verify
    assert "${{" not in verify.split("run: |")[1]
    assert "--clobber" not in verify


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


def setup_uv_versions() -> list[tuple[str, str, str | None, str | None, str]]:
    """(workflow, job, `version`, `checksum`, job's `runs-on`) for every setup-uv step."""
    found = []
    for name in ALL_WORKFLOWS:
        for job, lines in jobs((WORKFLOWS / name).read_text("utf-8")).items():
            for i, line in enumerate(lines):
                m = re.match(r"^(\s*)(?:- )?uses: astral-sh/setup-uv@", line)
                if not m:
                    continue
                step = []
                base = len(m[1]) - (0 if line.lstrip().startswith("- ") else 2)
                for nxt in lines[i + 1 :]:
                    if nxt.strip() and len(nxt) - len(nxt.lstrip()) <= base:
                        break
                    step.append(nxt)
                body = "\n".join(step)
                v = re.search(r"^\s+version: (.*?)\s*(?:#.*)?$", body, re.M)
                c = re.search(r"^\s+checksum: (.*?)\s*(?:#.*)?$", body, re.M)
                runs_on = re.search(r"^    runs-on: (.*?)\s*$", "\n".join(lines), re.M)
                assert runs_on, (name, job)
                checksum = c[1] if c else None
                found.append((name, job, v[1] if v else None, checksum, runs_on[1]))
    return found


def test_every_setup_uv_step_states_the_exact_project_uv_or_the_floor() -> None:
    steps = setup_uv_versions()
    assert [s for s in steps if s[2] is None] == []
    floor = [s for s in steps if s[2] == "${{ env.UV_FLOOR }}"]
    assert floor
    assert {s[1] for s in floor} == {"uv-floor"}
    exact = [s for s in steps if s not in floor]
    assert exact
    versions = {s[2] for s in exact}
    assert len(versions) == 1, exact
    (quoted,) = versions
    assert quoted is not None
    m = re.fullmatch(r'"(\d+\.\d+\.\d+)"', quoted)
    assert m, f"setup-uv version must be one quoted exact version: {quoted}"
    exact_uv = _version(m[1])
    assert project_uv_floor() <= exact_uv
    lower, upper = uv_build_range()
    assert lower <= exact_uv < upper


def test_the_linux_project_uv_steps_pin_one_archive_checksum() -> None:
    steps = setup_uv_versions()
    pinned = [s for s in steps if s[2] != "${{ env.UV_FLOOR }}" and s[4] == "ubuntu-latest"]
    assert {s[0] for s in pinned} >= {"ci.yml", "release.yml"}
    checksums = {s[3] for s in pinned}
    assert len(checksums) == 1, pinned
    assert re.fullmatch(r'"[0-9a-f]{64}"', checksums.pop() or ""), pinned
    assert [s for s in steps if s not in pinned and s[3] is not None] == []


def test_ci_triggers_are_exactly_these() -> None:
    on = re.search(r"^on:\n((?:  .*\n)+)", CI, re.M)
    assert on
    assert on[1].splitlines() == [
        "  push:",
        "    branches: [main]",
        "  pull_request:",
        "  schedule:",
        '    - cron: "17 5 * * 1"',
        "  workflow_dispatch:",
    ]


def test_ci_cancels_only_superseded_pull_request_runs() -> None:
    block = re.search(r"^concurrency:\n((?:  .*\n)+)", CI, re.M)
    assert block
    assert block[1].splitlines() == [
        "  group: ci-${{ github.event_name == 'pull_request' && github.ref || github.run_id }}",
        "  cancel-in-progress: ${{ github.event_name == 'pull_request' }}",
    ]


def test_every_ci_job_has_a_timeout() -> None:
    for name, job in jobs(CI).items():
        assert re.search(r"^    timeout-minutes: \d+$", "\n".join(job), re.M), name


def test_ci_permissions_are_minimal() -> None:
    assert re.search(r"^permissions:\n  contents: read\n\n", CI, re.M)
    assert len(re.findall(r"^\s*permissions:", CI, re.M)) == 2
    changes = "\n".join(jobs(CI)["changes"])
    assert "    permissions:\n      contents: read\n      pull-requests: read\n" in changes
    assert "write" not in CI


def test_ci_setup_uv_states_its_cache_choice() -> None:
    for name, job in jobs(CI).items():
        for i, line in enumerate(job):
            if "astral-sh/setup-uv@" in line:
                following = "\n".join(job[i + 1 : i + 6])
                assert re.search(r"^\s+enable-cache: (true|false)\b", following, re.M), name


def test_the_gate_waits_for_every_other_job() -> None:
    ci_jobs = jobs(CI)
    assert needs(ci_jobs["ci-gate"]) == set(ci_jobs) - {"ci-gate"}
    gate = "\n".join(ci_jobs["ci-gate"])
    assert "    name: ci gate" in gate
    assert "    if: ${{ always() }}" in gate
    assert "toJSON(needs)" in gate


def matrix_json(name: str) -> dict[str, list[dict[str, str]]]:
    found = re.search(rf"^\s+{name}: '(.*)'$", CI, re.M)
    assert found
    matrix: dict[str, list[dict[str, str]]] = json.loads(found[1])
    return matrix


def test_pull_request_and_push_matrices_cover_the_ci_pythons_without_macos() -> None:
    minors = [f"3.{m}" for m in pv.ci_minors(CI)]
    pr, push = matrix_json("MATRIX_PR"), matrix_json("MATRIX_PUSH")
    for matrix in (pr, push):
        assert list(matrix) == ["include"]
        assert all(set(leg) == {"os", "python"} for leg in matrix["include"])
        assert {leg["os"] for leg in matrix["include"]} <= {"ubuntu-latest", "windows-latest"}

    def pythons(matrix: dict[str, list[dict[str, str]]], os: str) -> list[str]:
        return [leg["python"] for leg in matrix["include"] if leg["os"] == os]

    assert pythons(pr, "ubuntu-latest") == minors
    assert pythons(pr, "windows-latest") == [min(minors)]
    assert pythons(push, "ubuntu-latest") == minors
    assert pythons(push, "windows-latest") == minors


def test_the_full_matrix_runs_only_weekly_or_by_hand_and_the_reduced_one_otherwise() -> None:
    ci_jobs = {name: "\n".join(job) for name, job in jobs(CI).items()}
    manual = "github.event_name == 'schedule' || github.event_name == 'workflow_dispatch'"
    assert manual in ci_jobs["test"]
    assert "pull_request" not in ci_jobs["test"].split("    runs-on:")[0]
    reduced = "github.event_name == 'pull_request' || github.event_name == 'push'"
    assert reduced in ci_jobs["test-matrix"]
    assert "fromJSON(needs.changes.outputs.matrix)" in ci_jobs["test-matrix"]
    assert "macos" in ci_jobs["test"]
    assert "macos" not in ci_jobs["test-matrix"]
    brew = re.compile(r"      - if: runner\.os == 'macOS'\n.*?run: brew install pass gnupg\n", re.S)
    assert len(brew.findall(ci_jobs["test"])) == 1
    full = brew.sub("", ci_jobs["test"].split("    steps:")[1])
    assert full == ci_jobs["test-matrix"].split("    steps:")[1]


def test_code_jobs_wait_for_the_changes_verdict() -> None:
    for name in ("test", "test-matrix", "free-threaded", "coverage", "uv-floor", "install-smoke"):
        job = "\n".join(jobs(CI)[name])
        assert needs(jobs(CI)[name]) == {"changes"}, name
        assert "needs.changes.outputs.code == 'true'" in job, name
    for name in ("changes", "checks", "plugin-validate"):
        assert not re.search(r"^    if:", "\n".join(jobs(CI)[name]), re.M), name


def test_the_changes_job_fails_closed_and_keeps_secrets_out_of_the_script() -> None:
    job = "\n".join(jobs(CI)["changes"])
    assert "actions/checkout" not in job
    assert 'gh api --paginate "repos/$REPO/pulls/$PR/files"' in job
    assert "previous_filename" in job
    assert "docs/ARCHITECTURE.md | README.md) code=true" in job
    assert "code=true\n" in job
    assert re.search(r"^\s+docs/\*\) ;;$", job, re.M)
    assert re.search(r"^\s+\*/\*\) code=true ;;$", job, re.M)


def test_ci_checks_run_every_step_even_after_a_failure() -> None:
    job = jobs(CI)["checks"]
    assert needs(job) == set()
    text = "\n".join(job)
    assert not re.search(r"^    if:", text, re.M)
    assert "fetch-depth: 0" in text
    steps = re.findall(r"^      - name: (\S+)\n((?:        .*\n?)+)", text + "\n", re.M)
    commands = {
        "lock": "uv lock --check",
        "audit": "uv audit --locked --preview-features audit-command",
        "audit-constraints": "python3 -I scripts/audit_constraints.py plugin/constraints.txt",
        "plugin-versions": "python3 -I scripts/plugin_versions.py check",
        "wheel-coverage": "python3 -I scripts/wheel_coverage.py",
        "changelog": "python3 -I scripts/changelog.py --check",
    }
    assert {name: body.split("run: ")[1].splitlines()[0] for name, body in steps} == commands
    for name, body in steps[1:]:
        assert "        if: ${{ !cancelled() }}\n" in body, name


def test_the_claude_cli_pin_names_its_owner() -> None:
    lines = CI.splitlines()
    pin = next(i for i, line in enumerate(lines) if "CLAUDE_PKG:" in line)
    assert any("Owner:" in line for line in lines[pin - 3 : pin])
    assert "DISABLE_AUTOUPDATER" in CI
    assert "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC" in CI


def test_plugin_validate_checks_plugin_and_marketplace_strictly() -> None:
    job = "\n".join(jobs(CI)["plugin-validate"])
    assert "plugin validate --strict plugin </dev/null" in job
    assert "plugin validate --strict . </dev/null" in job
    assert "plugin validate ." not in job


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


def head(text: str) -> str:
    return text.split("\njobs:")[0]


def test_the_eval_workflow_never_runs_for_a_pull_request_and_reads_contents_only() -> None:
    on = head(EVALS)
    assert not re.search(
        r"^  (pull_request|pull_request_target|schedule|workflow_run|issue_comment)", on, re.M
    )
    assert "workflow_dispatch:" in on
    assert re.search(r"^  push:\n    branches: \[main\]\n    paths:", on, re.M)
    assert re.search(r"^permissions:\n  contents: read$", on, re.M)
    assert "write" not in on


def test_the_eval_workflow_triggers_only_on_the_plugin_and_the_runner() -> None:
    paths = re.findall(r'^      - "([^"]+)"$', head(EVALS), re.M)
    assert paths == [
        "plugin/**",
        "scripts/run_plugin_evals.py",
        ".github/workflows/plugin-evals.yml",
    ]


def test_the_eval_workflow_skips_cleanly_without_a_secret_and_gates_every_later_step() -> None:
    job = jobs(EVALS)["evals"]
    text = "\n".join(job)
    assert "steps.credential.outputs.present" in text
    steps = re.split(r"^      - ", text, flags=re.M)[1:]
    assert len(steps) >= 4
    assert "id: credential" in steps[0]
    for step in steps[1:]:
        assert "if: steps.credential.outputs.present == 'true'" in step, step
    assert "::notice::" in steps[0]
    assert "exit 1" not in steps[0]
    assert "secrets." not in "".join(
        s for s in steps if "if: steps.credential" in s and "env:" not in s
    )


def test_the_eval_secrets_reach_only_the_two_steps_that_read_them_and_are_never_echoed() -> None:
    for line in EVALS.splitlines():
        if "secrets." in line:
            assert re.fullmatch(
                r"          (CLAUDE_CODE_OAUTH_TOKEN|ANTHROPIC_API_KEY): \$\{\{ secrets\.\1 \}\}",
                line,
            ), line
    assert EVALS.count("secrets.CLAUDE_CODE_OAUTH_TOKEN") == 2
    for script in run_scripts(EVALS):
        assert not re.search(r"echo[^\n]*\$\{?(CLAUDE_CODE_OAUTH_TOKEN|ANTHROPIC_API_KEY)", script)
        assert "set -x" not in script
        assert "env\n" not in script


def test_the_eval_workflow_runs_the_runner_with_a_cost_ceiling_and_the_pinned_cli() -> None:
    scripts = "\n".join(run_scripts(EVALS))
    assert "scripts/run_plugin_evals.py all" in scripts
    assert '--max-cost-usd "$MAX_COST_USD"' in scripts
    assert "--real-home" not in scripts
    for flag in ("--scaffold", "--allow-real-servers", "--mocks off"):
        assert flag not in scripts


def test_the_eval_workflow_installs_the_same_claude_cli_as_plugin_validate() -> None:
    pin = re.compile(r'^\s+(CLAUDE_PKG|CLAUDE_SHA512): "?([^"\n]+)"?$', re.M)
    assert dict(pin.findall(EVALS)) == dict(pin.findall("\n".join(jobs(CI)["plugin-validate"])))
    assert "sha512sum -c" in EVALS
    assert 'DISABLE_AUTOUPDATER: "1"' in EVALS


BUILTIN_VARS = {"GITHUB_ENV", "GITHUB_OUTPUT", "RUNNER_TEMP", "HOME", "PATH"}


def test_every_variable_a_run_step_reads_is_defined_in_env_or_by_the_step() -> None:
    defined = set(re.findall(r"^\s+([A-Z][A-Z0-9_]*):", EVALS, re.M))
    defined |= set(re.findall(r'echo "([A-Z][A-Z0-9_]*)=[^"]*" >> "\$GITHUB_ENV"', EVALS))
    for script in run_scripts(EVALS):
        assigned = set(re.findall(r"^\s*([A-Za-z_]\w*)=", script, re.M))
        used = set(re.findall(r"\$\{?([A-Za-z_]\w*)", script))
        assert used <= defined | assigned | BUILTIN_VARS, used - defined - assigned - BUILTIN_VARS


# Needs bash and jq: the ubuntu runners have both, the windows test-matrix legs do not.
BASH = shutil.which("bash") or "bash"
needs_bash = pytest.mark.skipif(
    sys.platform == "win32" or not shutil.which("bash") or not shutil.which("jq"),
    reason="needs bash and jq on a POSIX runner",
)


def job_script(name: str) -> str:
    """The job's single `run:` block, as bash receives it."""
    (script,) = run_scripts("\n".join(jobs(CI)[name]))
    return textwrap.dedent(script.split("\n", 1)[1])


def classify(
    tmp_path: Path, files: list[str] | None, event: str = "pull_request"
) -> dict[str, str]:
    """Run the `changes` script with a stub `gh` that lists `files` (None: the API call fails)."""
    stub = tmp_path / "bin"
    stub.mkdir(exist_ok=True)
    listing = tmp_path / "files"
    listing.write_text("".join(f"{f}\n" for f in files or []))
    command = "exit 1" if files is None else f"cat {listing}"
    (stub / "gh").write_text(f"#!/bin/sh\n{command}\n")
    (stub / "gh").chmod(0o755)
    out = tmp_path / "out"
    out.write_text("")
    env = {
        "PATH": f"{stub}{os.pathsep}{os.environ['PATH']}",
        "GITHUB_OUTPUT": str(out),
        "EVENT": event,
        "REPO": "o/r",
        "PR": "1",
        "MATRIX_PR": "pr-matrix",
        "MATRIX_PUSH": "push-matrix",
    }
    res = subprocess.run(  # noqa: S603
        [BASH, "-c", job_script("changes")], env=env, capture_output=True, text=True, check=False
    )
    assert res.returncode == 0, res.stderr
    return dict(line.split("=", 1) for line in out.read_text().splitlines())


CLASSIFY_CASES = {
    "docs-only": (["docs/PLAN.md", "docs/brand/banner.svg", "CHANGELOG.md", "CLAUDE.md"], "false"),
    "readme": (["README.md"], "true"),
    "readme-among-docs": (["docs/PLAN.md", "README.md"], "true"),
    "license": (["LICENSE"], "true"),
    "architecture": (["docs/ARCHITECTURE.md"], "true"),
    "nested-md": (["docs/PLAN.md", "plugin/README.md"], "true"),
    "mixed": (["docs/PLAN.md", "src/mailferret/limits.py"], "true"),
    "rename-out-of-code": (["docs/new.md", "src/mailferret/old.py"], "true"),
    "workflow": (["docs/PLAN.md", ".github/workflows/ci.yml"], "true"),
    "empty-list": ([], "true"),
    "api-failure": (None, "true"),
    "3000-files": ([f"docs/f{i}.md" for i in range(3000)], "true"),
    "2999-files": ([f"docs/f{i}.md" for i in range(2999)], "false"),
}


@needs_bash
@pytest.mark.parametrize("case", CLASSIFY_CASES)
def test_the_changes_script_skips_the_tests_only_for_docs(tmp_path: Path, case: str) -> None:
    files, code = CLASSIFY_CASES[case]
    assert classify(tmp_path, files)["code"] == code


@needs_bash
def test_the_changes_script_picks_the_matrix_and_runs_everything_off_pull_requests(
    tmp_path: Path,
) -> None:
    pr = classify(tmp_path, ["docs/PLAN.md"])
    assert (pr["code"], pr["matrix"]) == ("false", "pr-matrix")
    for event in ("push", "schedule", "workflow_dispatch"):
        out = classify(tmp_path, ["docs/PLAN.md"], event)
        assert (out["code"], out["matrix"]) == ("true", "push-matrix")


EVENTS = ["pull_request", "push", "schedule", "workflow_dispatch"]
SKIPPED_WITHOUT_CODE = (
    "test",
    "test-matrix",
    "free-threaded",
    "coverage",
    "uv-floor",
    "install-smoke",
)


def gate(event: str, code: str, results: dict[str, str]) -> int:
    needs_json = {
        job: {"result": result, "outputs": {"code": code} if job == "changes" else {}}
        for job, result in results.items()
    }
    res = subprocess.run(  # noqa: S603
        [BASH, "-c", job_script("ci-gate")],
        env={**os.environ, "NEEDS": json.dumps(needs_json), "EVENT": event},
        capture_output=True,
        text=True,
        check=False,
    )
    return res.returncode


def expected_results(event: str, code: str) -> dict[str, str]:
    other = "test" if event in ("pull_request", "push") else "test-matrix"
    results = dict.fromkeys(needs(jobs(CI)["ci-gate"]), "success")
    for job in SKIPPED_WITHOUT_CODE if code == "false" else (other,):
        if job in results:
            results[job] = "skipped"
    return results


@needs_bash
@pytest.mark.parametrize("event", EVENTS)
@pytest.mark.parametrize("code", ["true", "false"])
def test_the_gate_accepts_only_the_expected_outcome_of_every_job(event: str, code: str) -> None:
    expected = expected_results(event, code)
    assert gate(event, code, expected) == 0
    for job, result in expected.items():
        for other in ("success", "failure", "cancelled", "skipped"):
            if other != result:
                assert gate(event, code, {**expected, job: other}) == 1, (job, other)


@needs_bash
@pytest.mark.parametrize("event", EVENTS)
@pytest.mark.parametrize("code", ["", "maybe"])
def test_the_gate_fails_without_a_verdict_from_changes(event: str, code: str) -> None:
    assert gate(event, code, expected_results(event, "false")) == 1
