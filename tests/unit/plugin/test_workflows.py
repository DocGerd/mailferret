"""Line-based checks of the release and CI workflows (A§9.4, T-13); no YAML dependency."""

from __future__ import annotations

import re
import tomllib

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


def needs(job: list[str]) -> set[str]:
    for line in job:
        if m := re.fullmatch(r"    needs: \[?([\w, -]+?)\]?", line):
            return {n.strip() for n in m[1].split(",")}
    return set()


def project_uv() -> str:
    required = tomllib.loads((REPO / "pyproject.toml").read_text("utf-8"))["tool"]["uv"]
    return str(required["required-version"]).removeprefix("==")


@pytest.mark.parametrize("name", ["ci.yml", "release.yml", "plugin-evals.yml"])
def test_every_action_is_pinned_by_sha_with_a_version_comment(name: str) -> None:
    uses = [
        line
        for line in (WORKFLOWS / name).read_text("utf-8").splitlines()
        if re.match(r"^\s*(- )?uses:", line)
    ]
    assert uses
    assert [line for line in uses if not PINNED.fullmatch(line)] == []


@pytest.mark.parametrize("name", ["ci.yml", "release.yml", "plugin-evals.yml"])
def test_no_expression_is_interpolated_into_a_script(name: str) -> None:
    for script in run_scripts((WORKFLOWS / name).read_text("utf-8")):
        assert "${{" not in script, script


@pytest.mark.parametrize("name", ["ci.yml", "release.yml", "plugin-evals.yml"])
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
    assert needs(release_jobs["attest"]) == {"publish"}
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
