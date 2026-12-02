""".claude/hooks/commit_guard.py: one case per review finding. Run: python3 -m unittest discover -s tests/tooling -t ."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

from .support import EMAIL, ENV, GUARD, HOME, RepoCase, git, run
from .test_githooks import FULL, SELECTION

ENV_LINE = "IMAP_PASS" + "WORD=" + "s3cr3t" + "Value9"


class Guard(RepoCase):
    def guard_run(self, command: str, cwd: Path | None = None, raw: str | None = None,
                  env: dict[str, str] | None = None, mode: str = "pii") -> subprocess.CompletedProcess[str]:
        payload = raw if raw is not None else json.dumps(
            {"tool_input": {"command": command}, "cwd": str(cwd or self.repo)})
        res = run(["python3", str(GUARD), mode], self.repo, stdin=payload,
                  env={**ENV, "CLAUDE_PROJECT_DIR": str(self.repo), **(env or {})})
        self.assertNotIn(EMAIL, res.stderr)
        return res

    def guard(self, command: str, cwd: Path | None = None, raw: str | None = None,
              env: dict[str, str] | None = None) -> int:
        return self.guard_run(command, cwd, raw, env).returncode

    def stage_hit(self, root: Path) -> None:
        self.write("leak.txt", f"{EMAIL}\n", root=root)
        git(root, "add", "leak.txt")

    def worktree(self, path: Path) -> Path:
        git(self.repo, "worktree", "add", "-q", "-b", path.name, str(path))
        return path

    def test_clean_commit_passes(self) -> None:
        self.assertEqual(self.guard('git commit -m "fix: thing; more" 2>&1 | tail -1'), 0)
        self.assertEqual(self.guard("git status && git log --oneline -3"), 0)

    def test_cd_into_worktree_before_commit(self) -> None:
        wt = self.worktree(self.repo / ".claude" / "worktrees" / "wt")
        self.stage_hit(wt)
        self.assertEqual(self.guard("cd .claude/worktrees/wt && git commit -m x"), 2)

    def test_linked_worktree_outside_project(self) -> None:
        wt = self.worktree(self.tmp / "review-wt")
        self.stage_hit(wt)
        self.assertEqual(self.guard(f"git -C {wt} commit -m x"), 2)
        self.assertEqual(self.guard("git commit -m x", cwd=wt), 2)

    def test_foreign_repo_is_left_alone(self) -> None:
        other = self.tmp / "other"
        other.mkdir()
        git(other, "init", "-q")
        self.stage_hit(other)
        self.assertEqual(self.guard(f"cd {other} && git commit -m x"), 0)

    def test_inherited_git_env_blocks_commits(self) -> None:
        other = self.tmp / "other"
        other.mkdir()
        git(other, "init", "-q")
        # Literal, not derived from REDIRECTING_ENV, so a name dropped from it fails here.
        cases = {
            "GIT_DIR": {"GIT_DIR": str(other / ".git")},
            "GIT_WORK_TREE": {"GIT_WORK_TREE": str(other)},
            "GIT_INDEX_FILE": {"GIT_INDEX_FILE": str(other / ".git" / "index")},
            "GIT_COMMON_DIR": {"GIT_COMMON_DIR": str(other / ".git")},
            "GIT_OBJECT_DIRECTORY": {"GIT_OBJECT_DIRECTORY": str(other / ".git" / "objects")},
            "GIT_ALTERNATE_OBJECT_DIRECTORIES": {"GIT_ALTERNATE_OBJECT_DIRECTORIES": str(other / ".git" / "objects")},
            "GIT_NAMESPACE": {"GIT_NAMESPACE": "ns"},
            "GIT_CONFIG_PARAMETERS": {"GIT_CONFIG_PARAMETERS": f"'core.worktree={other}'"},
            "GIT_CONFIG_COUNT": {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.worktree",
                                 "GIT_CONFIG_VALUE_0": str(other)},
        }
        for name, env in cases.items():
            with self.subTest(name=name):
                res = self.guard_run("git commit -a -m x", env=env)
                self.assertEqual(res.returncode, 2)
                self.assertIn(name, res.stderr)
                self.assertNotIn(str(self.tmp), res.stderr)
                self.assertEqual(self.guard("git status", env=env), 0)

    def test_tests_mode_runs_pytest_without_git_env(self) -> None:
        self.write("pyproject.toml", "")
        stub, out = self.uv_stub()
        env = {"PATH": f"{stub.parent}{os.pathsep}{ENV['PATH']}", "UV_ENV_OUT": str(out), "GIT_PREFIX": "sub/"}
        res = self.guard_run("git commit -m x", env=env, mode="tests")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(out.read_text().split(), [])

    def test_tests_mode_blocks_when_nothing_is_collected(self) -> None:
        self.write("pyproject.toml", "")
        stub, out = self.uv_stub()
        env = {"PATH": f"{stub.parent}{os.pathsep}{ENV['PATH']}", "UV_ENV_OUT": str(out), "UV_EXIT": "5"}
        res = self.guard_run("git commit -m x", env=env, mode="tests")
        self.assertEqual(res.returncode, 2)
        self.assertIn("exit 5", res.stderr)

    def test_force_added_ignored_file(self) -> None:
        self.write(".env", ENV_LINE + "\n")
        self.assertEqual(self.guard("git add -f .env && git commit -m wip"), 2)
        self.assertEqual(self.guard("git add . && git commit -m wip"), 0)  # .env stays ignored

    def test_commit_message_is_scanned(self) -> None:
        self.assertEqual(self.guard(f'git commit -m "contact {EMAIL}"'), 2)
        self.assertEqual(self.guard(f"git commit -am 'see {HOME}/x'"), 2)
        self.assertEqual(self.guard(f"git commit -F - <<'EOF'\nfix: x\n\n{EMAIL}\nEOF"), 2)
        self.assertEqual(self.guard(f"git commit -m \"$(cat <<'EOF'\nfix: x\n\n{EMAIL}\nEOF\n)\""), 2)
        msg = self.write("msg.txt", f"{EMAIL}\n", root=self.tmp)
        self.assertEqual(self.guard(f"git commit -F {msg}"), 2)
        self.assertEqual(self.guard('git commit -m "Co-Authored-By: X <noreply@anthropic.com>"'), 0)

    def test_expansion_and_aliases_are_ambiguous(self) -> None:
        self.stage_hit(self.repo)
        for command in ("c=commit; git $c -m x", "git $(echo commit) -m x", "G=git; $G commit -m x",
                        "git ci -m x", "bash -c 'git commit -m x'"):
            with self.subTest(command=command):
                self.assertEqual(self.guard(command), 2)
        self.assertEqual(self.guard("git status"), 0)

    def test_line_continuation_and_process_substitution(self) -> None:
        self.stage_hit(self.repo)
        for command in ("git \\\n  commit -m x", "cat <(git commit -m x)", "diff <(git show HEAD) >(git commit -m x)"):
            with self.subTest(command=command):
                self.assertEqual(self.guard(command), 2)

    def test_line_continuation_keeps_commit_flags(self) -> None:
        self.write("README.md", f"{EMAIL}\n")  # unstaged: only `-a` commits it
        self.assertEqual(self.guard("git commit \\\n  -a -m x"), 2)

    def test_command_running_subcommands_are_ambiguous(self) -> None:
        self.stage_hit(self.repo)
        for command in ("git bisect run sh -c 'git commit -m x'", "git submodule foreach 'git commit -m x'"):
            with self.subTest(command=command):
                self.assertEqual(self.guard(command), 2)

    def test_wrapped_commit_scans_every_worktree_and_its_text(self) -> None:
        wt = self.worktree(self.repo / ".claude" / "worktrees" / "wt")
        self.stage_hit(wt)
        self.assertEqual(self.guard("echo x | xargs git commit -m x"), 2)
        git(wt, "reset", "-q")
        self.assertEqual(self.guard(f'sudo git commit -m "{EMAIL}"'), 2)
        self.assertEqual(self.guard(f'git commit -m x --trailer "Reported-by: R <{EMAIL}>"'), 2)

    def test_every_unknown_message_source_is_replaced_by_the_command(self) -> None:
        spec = importlib.util.spec_from_file_location("commit_guard", GUARD)
        assert spec and spec.loader
        guard = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = guard  # dataclasses resolve their module
        spec.loader.exec_module(guard)
        command = "git commit -F $A && git commit -F -"
        self.assertEqual(guard.analyse(command, self.repo).messages, [command])

    def test_unresolvable_target_fails_closed(self) -> None:
        self.assertEqual(self.guard("cd /nonexistent-mf-dir && git commit -m x"), 2)
        plain = self.tmp / "plain"
        plain.mkdir()
        self.assertEqual(self.guard("git commit -m x", cwd=plain), 2)

    def test_crash_fails_closed_for_possible_commits(self) -> None:
        self.assertEqual(self.guard("", raw='{"tool_input": "git commit -m x"'), 2)
        self.assertEqual(self.guard("", raw='{"tool_input": "ls"'), 0)
        bad_cwd = json.dumps({"tool_input": {"command": "git merge feature"}, "cwd": "/tmp/\u0000x"})
        self.assertEqual(self.guard("", raw=bad_cwd), 2)


class Selection(Guard):
    """Which tests the guard runs; the same policy as .githooks/hooks.py, judged on what the command will commit."""

    CMD = "run pytest -q -x -n auto --maxprocesses=4 "

    def setUp(self) -> None:
        super().setUp()
        self.write("pyproject.toml", "")
        for pkg in ("query", "auth"):
            self.write(f"tests/unit/{pkg}/test_a.py", "")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-q", "-m", "tests")

    def argv(self, command: str) -> str | None:
        stub, out = self.uv_stub()
        argv = self.tmp / "uv-argv"
        argv.unlink(missing_ok=True)
        env = {"PATH": f"{stub.parent}{os.pathsep}{ENV['PATH']}", "UV_ENV_OUT": str(out), "UV_ARGV_OUT": str(argv)}
        res = self.guard_run(command, env=env, mode="tests")
        self.assertEqual(res.returncode, 0, res.stderr)
        return argv.read_text().strip() if argv.exists() else None

    def stage(self, *paths: str) -> None:
        for rel in paths:
            self.write(rel, "x\n")
        git(self.repo, "add", "--", *paths)

    def test_selection_table_matches_the_githooks_one(self) -> None:
        spec = importlib.util.spec_from_file_location("mf_guard_selection", GUARD)
        assert spec and spec.loader
        guard = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = guard
        spec.loader.exec_module(guard)
        for paths, expected in SELECTION:
            with self.subTest(paths=paths):
                self.assertEqual(guard.targets(paths, self.repo / "tests" / "unit"), expected)

    def test_staged_docs_skip_the_tests_one_package_runs_its_own(self) -> None:
        self.stage("docs/a.md", "CHANGELOG.md")
        self.assertIsNone(self.argv("git commit -m x"))
        self.stage("src/mailferret/query/a.py")
        self.assertEqual(self.argv("git commit -m x"), self.CMD + "tests/unit/query")

    def test_nothing_staged_runs_everything(self) -> None:
        self.assertEqual(self.argv("git commit -m x"), self.CMD + FULL[0])

    def test_unstaged_changes_count_when_the_command_commits_them(self) -> None:
        self.stage("docs/a.md")
        self.write("src/mailferret/limits.py", "x\n")
        self.assertIsNone(self.argv("git commit -m x"))  # the unstaged file is not committed
        self.assertEqual(self.argv("git commit -am x"), self.CMD + FULL[0])
        self.assertEqual(self.argv("git add -A && git commit -m x"), self.CMD + FULL[0])

    def test_unseen_content_runs_everything(self) -> None:
        self.stage("docs/a.md")
        for command in ("git rm -q README.md && git commit -m x", "git mv README.md docs/r.md && git commit -m x",
                        "git am p.mbox", "c=commit; git $c -m x", "git add -f docs/b.md && git commit -m x"):
            with self.subTest(command=command):
                self.assertEqual(self.argv(command), self.CMD + FULL[0])

    def test_replay_only_commands_skip_the_tests(self) -> None:
        for command in ("git pull -q --ff-only", "git rebase main", "git stash", "git stash pop", "git merge feature",
                        "git cherry-pick abc", "git revert abc", "git pull --rebase -q", "git merge --abort",
                        f"git -C {self.repo} pull", f"cd {self.repo} && git pull",
                        "bash -c 'git pull'", 'sh -c "git pull"'):
            with self.subTest(command=command):
                self.assertIsNone(self.argv(command))

    def test_content_creating_and_ambiguous_commands_run_the_tests(self) -> None:
        for command in ("git commit -m x", "git am p.mbox", "git commit-tree HEAD^{tree}", "git filter-branch -f",
                        "git pull && git commit -m x", "git frobnicate", "git 'commit -m x", "bash -c 'git $c'", "bash -c 'git commit -m x'",
                        "git merge --continue", "git rebase --continue", "git cherry-pick --continue",
                        "git revert --continue", "git rebase --exec 'x' main", "git rebase --exec=make main",
                        "git rebase -x make main", "git rebase -i HEAD~2", "git rebase --edit-todo",
                        "GIT_SEQUENCE_EDITOR=true git rebase -i HEAD~2", "git pull --rebase=interactive",
                        "git revert -e abc", "git merge --frobnicate x",
                        "git -c pull.rebase=interactive pull", "git -c sequence.editor=x rebase main",
                        "git -c core.editor=x merge feature", "GIT_EDITOR=x git revert abc",
                        "GIT_SEQUENCE_EDITOR=x git -c pull.rebase=i pull", "git --config-env=pull.rebase=V pull",
                        "git --exec-path=/x pull",
                        "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=pull.rebase GIT_CONFIG_VALUE_0=interactive git pull",
                        "env FOO=1 git pull",
                        "git config pull.rebase interactive && git config sequence.editor x && git pull",
                        "git config pull.rebase i; git pull -q",
                        "printf '[pull]\\n\\trebase = interactive\\n' >> .git/config && git pull",
                        "export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=pull.rebase GIT_CONFIG_VALUE_0=interactive; git pull",
                        "export GIT_CONFIG_GLOBAL=/x; git pull", "export GIT_EDITOR=x; git revert abc",
                        "declare -x GIT_CONFIG_PARAMETERS=y; git pull", "FOO=1; git pull", "git pull | cat",
                        "git diff --output=x && git pull", "git remote add x y && git pull",
                        "git status && git pull", "git pull > out", "git pull >> out", "git pull &> out",
                        "git pull 2> out", "make && bash -c 'git pull'",
                        'cd "$(git config pull.rebase i; echo .)" && git pull',
                        'pushd "`git config pull.rebase i`" && git pull',
                        'git pull > "$(git config pull.rebase i; echo /dev/null)"',
                        'git pull 2> "$(git config pull.rebase i)"',
                        'git status > "$(git config pull.rebase i; echo /dev/null)" && git pull',
                        "git pull < <(git config pull.rebase i)", "git pull > >(git config pull.rebase i)",
                        "GIT_EDITOR=x bash -c 'git revert abc'", "env GIT_EDITOR=x sh -c 'git revert abc'",
                        "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=pull.rebase GIT_CONFIG_VALUE_0=i bash -c 'git pull'",
                        "GIT_EDITOR=x; bash -c 'git revert abc'", 'cd "$D" && git pull', 'cd "${X}" && git pull',
                        "git pull ${X}", 'git revert "${REV}"',
                        "git pull \"<<EOF\"\n$(git config pull.rebase i)\nEOF\ngit pull",
                        "git pull \"<<EOF\"\n`git config pull.rebase i`\nEOF\ngit pull",
                        "git revert \"<<EOF\n$(git commit -qam x)\nEOF\n\"",
                        "git pull \"<<EOF\n\"; git commit -qam x; git pull \"\nEOF\n\"",
                        "git pull \"<<EOF\n\"; git config pull.rebase i; git pull; echo \"\nEOF\n\"",
                        "git rebase -q\\\ni HEAD~2", "git pull --rebase\\\n=interactive",
                        "git rebase -q\\\nx make main", "git pull $\\\n(true)",
                        "git rebase {-i,HEAD~2}", "git rebase {-qi,} HEAD~2", "git pull {--rebase=interactive,}",
                        "git rebase {-x,make} main", "git rebase [-]i HEAD~2",
                        "! git pull", "git pull !x", 'git rebase "-i"', "git pull '--rebase=interactive'",
                        "git rebase ~root", "git pull @{; git rebase {-i,HEAD~2}",
                        'git pull "@{"; git pull {--rebase=interactive,}', "git pull # x",
                        "bash -c 'cd \"$(git config pull.rebase interactive)\"'; git pull",
                        "bash -c 'cd \"`git config pull.rebase interactive`\"'; git pull",
                        "bash -c 'cd \"$(git commit -qam x)\"'; git pull",
                        "bash -c 'git rebase -q\\\ni HEAD~2'",
                        "bash -c -e 'git rebase -i HEAD~2'", "bash -c -- 'git rebase -i HEAD~2'",
                        "sh -c +x 'git rebase -i HEAD~2'", "bash -c -e 'git commit -qam x'"):
            with self.subTest(command=command):
                self.assertEqual(self.argv(command), self.CMD + FULL[0])

    def test_unresolvable_cd_before_a_replay_is_blocked(self) -> None:
        self.assertEqual(self.guard("cd @{; git rebase {-i,HEAD~2}"), 2)

    def test_pii_scan_still_runs_for_pull(self) -> None:
        self.stage_hit(self.repo)
        self.assertEqual(self.guard("git pull -q --ff-only"), 2)

    def test_pull_follows_the_rebase_config(self) -> None:
        self.assertIsNone(self.argv("git pull"))
        for value in ("true", "false"):
            git(self.repo, "config", "pull.rebase", value)
            self.assertIsNone(self.argv("git pull"), value)
        for key, value in (("pull.rebase", "interactive"), ("pull.rebase", "merges"),
                           ("branch.main.rebase", "i")):
            with self.subTest(key=key, value=value):
                git(self.repo, "config", "pull.rebase", "true")
                git(self.repo, "config", key, value)
                self.assertEqual(self.argv("git pull"), self.CMD + FULL[0])
                self.assertEqual(self.argv("bash -c 'git pull'"), self.CMD + FULL[0])
