""".githooks: the sh wrappers start Python, commit-msg scans the message content, never its path, and pre-commit
scans the index git names while the tests run without git's env."""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType

from .support import EMAIL, ENV, HOME, REPO, RepoCase, git, run


class CommitMsg(RepoCase):
    def test_message_path_is_not_scanned(self) -> None:
        shutil.copytree(REPO / ".githooks", self.repo / ".githooks")
        msg = self.write("q+" + HOME + "/COMMIT_EDITMSG", "fix: clean\n", root=self.tmp)
        hook = str(self.repo / ".githooks" / "commit-msg")
        self.assertEqual(run(["sh", hook, str(msg)], self.repo).returncode, 0)
        msg.write_text(f"fix: {EMAIL}\n")
        res = run(["sh", hook, str(msg)], self.repo)
        self.assertNotEqual(res.returncode, 0)
        self.assertNotIn(EMAIL, res.stdout + res.stderr)


class PreCommit(RepoCase):
    def test_scanner_keeps_git_env_and_tests_drop_it(self) -> None:
        shutil.copytree(REPO / ".githooks", self.repo / ".githooks")
        self.write("pyproject.toml", "")
        stub, out = self.uv_stub()
        alt_index = self.tmp / "alt-index"
        shutil.copy(self.repo / ".git" / "index", alt_index)
        self.write("leak.txt", f"{EMAIL}\n")
        run(["git", "add", "leak.txt"], self.repo, env={**ENV, "GIT_INDEX_FILE": str(alt_index)}, check=True)
        hook = str(self.repo / ".githooks" / "pre-commit")
        hook_env = {**ENV, "PATH": f"{stub.parent}{os.pathsep}{ENV['PATH']}", "UV_ENV_OUT": str(out),
                    "GIT_DIR": str(self.repo / ".git"), "GIT_PREFIX": ""}
        blocked = run(["sh", hook], self.repo, env={**hook_env, "GIT_INDEX_FILE": str(alt_index)})
        self.assertNotEqual(blocked.returncode, 0)
        self.assertNotIn(EMAIL, blocked.stdout + blocked.stderr)
        self.assertFalse(out.exists())
        res = run(["sh", hook], self.repo, env={**hook_env, "GIT_INDEX_FILE": str(self.repo / ".git" / "index")})
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(out.read_text().split(), [])

    def test_tests_block_when_nothing_is_collected(self) -> None:
        shutil.copytree(REPO / ".githooks", self.repo / ".githooks")
        self.write("pyproject.toml", "")
        stub, out = self.uv_stub()
        hook_env = {**ENV, "PATH": f"{stub.parent}{os.pathsep}{ENV['PATH']}", "UV_ENV_OUT": str(out),
                    "GIT_DIR": str(self.repo / ".git"), "UV_EXIT": "5"}
        res = run(["sh", str(self.repo / ".githooks" / "pre-commit")], self.repo, env=hook_env)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("exit 5", res.stdout + res.stderr)


def load(path: Path, name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


FULL = ["tests/unit"]
SELECTION = [
    ([], FULL),
    (["CHANGELOG.md", "CLAUDE.md", "docs/PLAN.md", "docs/brand/banner.svg"], None),
    (["README.md"], FULL),
    (["LICENSE"], FULL),
    (["CHANGELOG.md", "README.md"], FULL),
    (["docs/ARCHITECTURE.md"], FULL),
    (["plugin/README.md"], FULL),
    (["CHANGELOG.md", "src/mailferret/query/search.py"], ["tests/unit/query"]),
    (["src/mailferret/query/data/x.json"], ["tests/unit/query"]),
    (["tests/unit/query/test_a.py", "tests/unit/query/sub/test_b.py"], ["tests/unit/query"]),
    (["tests/unit/query/timing.py"], FULL),
    (["tests/unit/query/boxes.py", "src/mailferret/query/a.py"], FULL),
    (["tests/unit/query/__init__.py"], FULL),
    (["tests/unit/query/data.json"], FULL),
    (["tests/unit/query/helper_test.py"], FULL),
    (["tests/unit/auth/mailbox.py"], FULL),
    (["tests/unit/conftest.py"], FULL),
    (["src/mailferret/query"], FULL),
    (["src/other/query/a.py"], FULL),
    (["src/mailferret/query/a.py", "tests/unit/auth/test_b.py"], ["tests/unit/auth", "tests/unit/query"]),
    (["src/mailferret/limits.py"], FULL),
    (["src/mailferret/nopkg/a.py"], FULL),
    (["tests/unit/query/conftest.py"], FULL),
    (["tests/unit/query/support.py"], FULL),
    (["tests/unit/test_limits.py"], FULL),
    (["tests/support/x.py", "src/mailferret/query/a.py"], FULL),
    (["pyproject.toml"], FULL),
    (["uv.lock", "docs/PLAN.md"], FULL),
    ([".github/workflows/ci.yml"], FULL),
    (["scripts/pii_check.py"], FULL),
]


class Selection(RepoCase):
    """Which tests a commit runs: docs-only none, one package its own, anything unsure all of tests/unit."""

    def setUp(self) -> None:
        super().setUp()
        shutil.copytree(REPO / ".githooks", self.repo / ".githooks")
        self.write("pyproject.toml", "")
        for pkg in ("query", "auth"):
            self.write(f"tests/unit/{pkg}/test_a.py", "")
        git(self.repo, "add", "tests")
        git(self.repo, "commit", "-q", "-m", "tests")

    def hook(self, argv: Path | None = None) -> subprocess.CompletedProcess[str]:
        stub, out = self.uv_stub()
        env = {**ENV, "PATH": f"{stub.parent}{os.pathsep}{ENV['PATH']}", "UV_ENV_OUT": str(out),
               "GIT_DIR": str(self.repo / ".git")}
        if argv:
            env["UV_ARGV_OUT"] = str(argv)
        return run(["sh", str(self.repo / ".githooks" / "pre-commit")], self.repo, env=env)

    def argv(self, *staged: str) -> str | None:
        for rel in staged:
            self.write(rel, "x\n")
        git(self.repo, "add", "-A", "--", *staged)
        argv = self.tmp / "uv-argv"
        res = self.hook(argv)
        self.assertEqual(res.returncode, 0, res.stderr)
        return argv.read_text().strip() if argv.exists() else None

    def test_docs_only_skips_the_tests_but_not_the_scan(self) -> None:
        self.assertIsNone(self.argv("CHANGELOG.md", "docs/a.md"))
        self.write("docs/leak.md", f"{EMAIL}\n")
        git(self.repo, "add", "docs/leak.md")
        self.assertNotEqual(self.hook().returncode, 0)

    def test_one_package_runs_its_own_tests_on_at_most_four_workers(self) -> None:
        self.assertEqual(self.argv("src/mailferret/query/a.py", "tests/unit/query/test_b.py"),
                         "run pytest -q -x -n auto --maxprocesses=4 tests/unit/query")

    def test_unsure_runs_every_unit_test(self) -> None:
        for staged in ("pyproject.toml", "src/mailferret/limits.py", "src/mailferret/nopkg/a.py",
                       "docs/ARCHITECTURE.md"):
            with self.subTest(staged=staged):
                self.assertEqual(self.argv(staged), "run pytest -q -x -n auto --maxprocesses=4 tests/unit")
                git(self.repo, "reset", "-q")

    def test_selection_table(self) -> None:
        hooks = load(REPO / ".githooks" / "hooks.py", "mf_githooks")
        unit = self.repo / "tests" / "unit"
        for paths, expected in SELECTION:
            with self.subTest(paths=paths):
                self.assertEqual(hooks.targets(paths, unit), expected)
