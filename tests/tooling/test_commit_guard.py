""".claude/hooks/commit_guard.py: one case per review finding. Run: python3 -m unittest discover -s tests/tooling -t ."""

from __future__ import annotations

import importlib.util
import json
import os
import random
import shutil
import shlex
import subprocess
import tempfile
import time
import unittest
import sys
from pathlib import Path

from tests.unit.content.timing import assert_scales_linearly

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

    def test_literal_heredoc_message_selects_the_affected_tests(self) -> None:
        self.stage("src/mailferret/query/a.py")
        command = "git commit -m \"$(cat <<'EOF'\nfix: x\n\nbody with \"q\" 'a'\nEOF\n)\""
        self.assertEqual(self.argv(command), self.CMD + "tests/unit/query")
        self.stage("docs/a.md")
        git(self.repo, "reset", "-q", "src")
        self.assertIsNone(self.argv(command))
        unquoted = "git commit -m \"$(cat <<EOF\nfix: x\nEOF\n)\""
        self.assertEqual(self.argv(unquoted), self.CMD + FULL[0])

    def test_literal_heredoc_message_body_is_scanned(self) -> None:
        self.assertEqual(self.guard(f"git commit -m \"$(cat <<'EOF'\nfix: x\n\"{EMAIL}\" 'y'\nEOF\n)\""), 2)
        self.assertEqual(self.guard("git commit -m \"$(cat <<'EOF'\nfix: clean\nEOF\n)\""), 0)

    def test_message_of_an_unparsable_commit_is_scanned(self) -> None:
        self.assertEqual(self.guard(f"git commit -m 'contact {EMAIL}"), 2)

    def test_message_of_commit_tree_is_scanned(self) -> None:
        self.assertEqual(self.guard(f"git commit-tree -m 'contact {EMAIL}' HEAD^{{tree}}"), 2)
        self.assertEqual(self.guard(f"git filter-branch --msg-filter 'echo {EMAIL}' HEAD"), 2)

    def test_commit_in_a_redirection_target_is_scanned(self) -> None:
        self.stage_hit(self.repo)
        for command in ('true > "$(git commit -qam x)"', 'echo hi 2> "`git commit -qam x`"',
                        'c=commit; echo "$(git $c -qam x)"', "sh <<< 'git commit -qam x'",
                        "bash <<EOF\ngit commit -qam x\nEOF", "cat <<EOF\nEOF\ngit commit -qam x\nEOF"):
            with self.subTest(command=command):
                self.assertEqual(self.guard(command), 2)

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


def load_guard(path: Path, name: str):  # type: ignore[no-untyped-def]
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class Analysis(unittest.TestCase):
    """analyse() on its own: what a command is judged to do, without a repository."""

    guard = load_guard(GUARD, "mf_commit_guard_analysis")
    cwd = Path("/nonexistent/repo")

    def analyse(self, command: str):  # type: ignore[no-untyped-def]
        return self.guard.analyse(command, self.cwd)

    def assertCommits(self, commands: tuple[str, ...], **flags: bool) -> None:
        for command in commands:
            with self.subTest(command=command):
                result = self.analyse(command)
                self.assertTrue(result.detected)
                for name, value in flags.items():
                    self.assertEqual(getattr(result, name), value, name)

    def assertQuiet(self, commands: tuple[str, ...], **flags: bool) -> None:
        for command in commands:
            with self.subTest(command=command):
                result = self.analyse(command)
                self.assertFalse(result.detected)
                for name, value in flags.items():
                    self.assertEqual(getattr(result, name), value, name)

    def test_segments_keep_redirection_operands(self) -> None:
        segs, _, redirected = self.guard.segments("cat < a >> b 2>&1 | wc")
        self.assertTrue(redirected)
        self.assertEqual(segs[0], (["cat", "2"], [("<", "a"), (">>", "b"), (">&", "1")]))
        self.assertEqual(segs[1], (["wc"], []))
        self.assertEqual(self.guard.segments("echo a;>f git status")[0],
                         [(["echo", "a"], []), (["git", "status"], [(">", "f")])])

    def test_substitution_in_a_redirection_target(self) -> None:
        self.assertCommits(('true > "$(git commit -qam x)"', "echo hi 2> \"`git commit -qam x`\"",
                            'git log >> "$(git commit -qam x)"', "cat < <(git commit -qam x)"))

    def test_substitution_inside_any_word(self) -> None:
        self.assertCommits(('c=commit; echo "$(git $c -qam x)"', "c=commit; echo \"`git $c -qam x`\"",
                            'git log "$(git commit -qam x)"', 'echo "a $(echo b; git commit -qam x) c"',
                            'echo "$(echo "$(git commit -qam x)")"'))

    def test_substitution_quoting_follows_bash_not_the_token(self) -> None:
        self.assertCommits(('c=commit; echo "$(echo "it\'s"; git $c -qam y; echo "it\'s")"',
                            'c=commit; true "$(echo \\); git $c -qam y)"',
                            'c=commit; true "$(echo \')\'; git $c -qam y)"'))

    def test_unbalanced_substitution_that_mentions_git_fails_closed(self) -> None:
        self.assertCommits(('echo "$(git status', "echo `git status", 'echo "$(echo a # )\n git status)"',
                            'echo "$(case x in x) git status;; esac)"'), ambiguous=True, all_worktrees=True)
        self.assertQuiet(('echo "$(date', "echo `date"))

    def test_variables_and_quiet_substitutions_stay_undetected(self) -> None:
        self.assertQuiet(('git log > "$f"', 'x="$(grep -c "foo bar" f)"; git status', "echo $HOME",
                          'git log -1 --format="$(echo %h)"', "git diff <(echo a) <(echo b)"))

    def test_process_substitution_is_still_detected(self) -> None:
        self.assertCommits(("diff <(git commit -qam x) f", "tee >(git commit -qam x) < f"))

    def test_here_strings_and_heredocs_into_an_executing_reader(self) -> None:
        self.assertCommits(("sh <<< 'git commit -qam x'", "bash <<EOF\ngit commit -qam x\nEOF",
                            "sudo bash <<'EOF'\ngit commit -qam x\nEOF", "cat <<'EOF' | sh\ngit commit -qam x\nEOF",
                            "cat <<'EOF' | bash -s\ngit commit -qam x\nEOF", "xargs -0 <<'EOF'\ngit commit -qam x\nEOF",
                            "sed -n p <<< 'git commit -qam x'", "<<< 'git commit -qam x' bash",
                            "bash <<'EOF'\ngit commit -qam x\nEOF\ntrue"))

    def test_heredoc_body_that_a_naive_strip_would_hide(self) -> None:
        self.assertCommits(("cat <<EOF\nEOF\ngit commit -qam x\nEOF", 'echo "<<EOF"\ngit commit -qam x\nEOF',
                            "echo $((1<<A))\ngit commit -qam x\nA", "echo hi # <<EOF\ngit commit -qam x\nEOF",
                            "cat <<-EOF\n\tEOF\ngit commit -qam x\nEOF", "cat <<EOF\n$(git commit -qam x)\nEOF",
                            "cat <<EOF\n`git commit -qam x`\nEOF",
                            "cat <<EOF\n  EOF\nfoo\nEOF\ngit commit -qam x",
                            "echo `true`; cat <<EOF\nEOF\ngit commit -qam x\nEOF",
                            "cat <<A <<B\nA\nB\ngit commit -qam x\nA\nB", "cat <<EOF\\\n\nEOF\ngit commit -qam x\nEOF",
                            "cat <<$'EOF'\nEOF\ngit commit -qam x\nEOF", "cat <<EOF\n$(echo)\nEOF\ngit commit -qam x"))
        replay = self.analyse('git pull "<<EOF\n"; git add -A; git commit -qm x; git pull "\nEOF\n"')
        self.assertTrue(replay.detected and replay.adds)

    def test_unterminated_or_near_miss_terminators_stay_visible(self) -> None:
        self.assertCommits(("cat <<EOF\ngit commit -qam x", "cat <<EOF\ngit commit -qam x\nEOF ",
                            "cat <<'EOF'\ngit commit -qam x\nEO"))

    def test_data_heredocs_stay_quiet(self) -> None:
        self.assertQuiet(("cat > f <<'EOF'\nnotes: git commit -qam x\nEOF",
                          "gh pr create --body-file - <<'EOF'\nit's a 'body'\nEOF",
                          "cat > f <<'EOF'\ngit commit -qam x\nEOF\ngit status", "git log | cat <<< 'hello'",
                          "tee f <<EOF\nplain text\nEOF", "cat <<EOF\n$HOME and ${X}\nEOF", 'echo "<<EOF"',
                          "cat  <<-EOF\n\tgit commit -qam x\n\tEOF", "cat <<'EOF'\n$(git commit -qam x)\nEOF"))

    def test_heredoc_body_is_a_message_of_a_commit(self) -> None:
        result = self.analyse("git commit -F - <<'EOF'\nfix: body line\nEOF")
        self.assertTrue(result.detected)
        self.assertEqual(result.messages, ["fix: body line"])
        self.assertFalse(result.ambiguous)

    def test_heredocs_after_an_unsure_prefix_are_not_cut(self) -> None:
        for prefix in ("echo $(true); ", "echo `true`; ", "(true) && ", "echo ${X}; ", "echo $'a'; "):
            with self.subTest(prefix=prefix):
                self.assertTrue(self.analyse(f"{prefix}cat <<EOF\nEOF\ngit commit -qam x\nEOF").detected)

    def test_many_heredocs_stay_bounded(self) -> None:
        self.assertTrue(self.analyse("cat <<EOF\nx\nEOF\n" * 40 + "git commit -qam x").detected)
        self.assertTrue(self.analyse("cat <<EOF\n" * 3000 + "git commit -qam x").detected)

    def test_literal_heredoc_message_is_not_ambiguous(self) -> None:
        body = "fix: thing\n\nhas \"double\" and 'single' and $(git commit -qam z) and `x`"
        result = self.analyse(f"git commit -m \"$(cat <<'EOF'\n{body}\nEOF\n)\"")
        self.assertTrue(result.detected)
        self.assertFalse(result.ambiguous)
        self.assertFalse(result.all_worktrees)
        self.assertIn(body, result.messages)
        self.assertFalse(self.analyse("git commit -m \"$(cat <<\"EOF\"\nfix: x\nEOF\n  )\"").ambiguous)
        self.assertFalse(
            self.analyse("git add f && git commit -qm \"$(cat <<'EOF'\nx\nEOF\n)\" && git status").ambiguous)

    def test_other_heredoc_message_forms_stay_ambiguous(self) -> None:
        self.assertCommits(("git commit -m \"$(cat <<EOF\nfix: $(date)\nEOF\n)\"",
                            "git commit -m \"$(cat <<'EOF'\nx\nEOF\ngit status\n)\"",
                            "git commit -m \"$(cat <<'EOF'\nx\nEOF\n) extra\"",
                            "git commit -m \"$(cat <<'EOF'\nx\nEOF ) \"",
                            "git commit -m \"$(cat <<'EOF'\nx\n\"",
                            "git commit -m \"$(cat <<'EOF'\nx)\nEOF\ngit commit -qam y\n)\"",
                            "git commit -m \"$(echo hi; cat <<'EOF'\nx\nEOF\n)\"",
                            "git commit -m \"$(cat <<'EOF'\nx\nEOF\n)\" \"$(date)\" $x"), ambiguous=True)

    def test_unquoted_heredoc_message_analyses_its_substitutions(self) -> None:
        self.assertCommits(("echo \"$(cat <<EOF\n$(git commit -qam x)\nEOF\n)\"",
                            "git log -1 \"$(cat <<EOF\nx\nEOF\n)\""))
        self.assertTrue(self.analyse("git log \"$(cat <<EOF\nx\nEOF\n)\"").ambiguous)

    def test_unparsable_command_keeps_its_text_as_a_message(self) -> None:
        result = self.analyse("git commit -m 'unbalanced")
        self.assertTrue(result.detected and result.ambiguous and result.all_worktrees)
        self.assertEqual(result.messages, ["git commit -m 'unbalanced"])
        self.assertFalse(self.analyse("echo 'unbalanced").detected)

    def test_ansi_c_quoting_in_the_command_position_fails_closed(self) -> None:
        self.assertCommits(("g$'it' commit -qam x", "git $'commit' -qam x"), ambiguous=True)
        self.assertQuiet(("echo $'a\\tb'",))

    def test_git_options_that_run_programs_before_a_read_only_subcommand(self) -> None:
        self.assertCommits(("git -c core.fsmonitor=x status", "git -c core.pager=x log", "git -c alias.x=y log",
                            "git --config-env=core.pager=V log", "git --exec-path=/x status",
                            "git --git-dir=x status", "git --work-tree=x status",
                            "git -c color.ui=always -c core.editor=x diff"), ambiguous=True)
        self.assertQuiet(("git --no-pager diff", "git -P log", "git --no-optional-locks status", "git --paginate log",
                          "git -c color.ui=always log", "git -c core.quotepath=off -c advice.x=false status",
                          "git -c user.name=a -c user.email=b@example.com log", "git -C sub diff"), ambiguous=False)

    def test_read_only_forms_are_not_commits(self) -> None:
        self.assertQuiet(("git cherry main", "git symbolic-ref HEAD", "git merge-tree a b c", "git notes show HEAD",
                          "git notes list", "git submodule status", "git submodule summary", "git bisect start",
                          "git bisect good", "git bisect bad", "git bisect new", "git bisect old",
                          "git bisect reset", "git bisect log", "git bisect visualize", "git bisect view",
                          "git stash list", "git stash show -p"), ambiguous=False)

    def test_forms_that_run_commands_or_write_stay_ambiguous(self) -> None:
        self.assertCommits(("git bisect run make", "git bisect replay f", "git submodule foreach 'git status'",
                            "git submodule update", "git notes add -m x", "git notes edit", "git notes append -m x",
                            "git notes copy a b", "git notes merge x", "git notes remove", "git notes prune",
                            "git notes", "git bisect", "git submodule"), ambiguous=True)
        self.assertCommits(("git stash", "git stash pop", "git stash push -m x"))

    def test_exported_git_env_redirects_a_later_commit(self) -> None:
        self.assertCommits(("export GIT_INDEX_FILE=/x; git commit -m x", "declare -x GIT_DIR=/x; git commit -m x",
                            "typeset GIT_WORK_TREE=/x\ngit commit -m x", "readonly GIT_COMMON_DIR=/x; git commit -m x",
                            "local GIT_OBJECT_DIRECTORY=/x; git commit -m x",
                            "export A=1 GIT_NAMESPACE=x; git commit -m x",
                            "export GIT_INDEX_FILE=/x; bash -c 'git commit -m x'",
                            "export GIT_CONFIG_COUNT=1; git commit -m x"), ambiguous=True, all_worktrees=True)
        self.assertCommits(("export FOO=1; git commit -m x", "export GIT_EDITOR=x; git commit -m x",
                            "git commit -m x"), ambiguous=False, all_worktrees=False)
        self.assertQuiet(("export GIT_INDEX_FILE=/x; git status",))

    def test_messages_of_commit_tree_and_filter_branch(self) -> None:
        self.assertEqual(self.analyse('git commit-tree -p HEAD -m "note" HEAD^{tree}').messages, ["note"])
        self.assertEqual(self.analyse("git commit-tree -mnote T").messages, ["note"])
        self.assertEqual(self.analyse("git filter-branch --msg-filter 'sed s/a/b/' HEAD").messages, ["sed s/a/b/"])
        self.assertEqual(self.analyse("git filter-branch --env-filter=export HEAD").messages, ["export"])
        self.assertEqual(self.analyse("git filter-branch --tree-filter 'rm f' -- --all").messages, ["rm f"])
        self.assertTrue(self.analyse("git commit-tree -F msg T").message_files)

    def test_earlier_catches_stay_caught(self) -> None:
        self.assertCommits(("trap 'git commit -qam x' EXIT", "alias g='git commit'; g",
                            "mapfile -C 'git commit -qam x' -c1 a",
                            'git commit -m "#$(GIT_INDEX_FILE=/x git commit -qam y)"', "g''it commit -qam x",
                            "'git' commit -qam x", "\\git commit -qam x", "eval 'git commit -qam x'",
                            "cat <(git commit -qam x)", "tee >(git commit -qam x)", "diff <(git commit -qam x) f"))

    def test_nothing_escapes_analyse(self) -> None:
        nasty = ["", "\0", "git \0 commit", "cd ~\0x && git commit -m x", '"$(' * 3000,
                 "$(" * 3000 + "git commit" + ")" * 3000, "`" * 5000, "<<EOF\n" * 3000, "<<<" * 3000,
                 "(" * 5000 + "git commit", "git commit -m '" + "\\" * 4001, "$((" * 2000,
                 "\\\n" * 5000 + "git commit", "git " + "$'" * 2000, "\n" * 5000 + "git commit",
                 "git commit -m \"$(cat <<'EOF'\n" + "x\n" * 5000 + "EOF\n)\"",
                 "bash -c '" * 50 + "git commit" + "'" * 50, 'bash -c "' * 20 + "git commit" + '"' * 20,
                 "\udc80git commit", "git commit \x7f\x1b[0m\r\n"]
        rng = random.Random(7)
        alphabet = list("gitcomm $()`'\"\\<>|;&#\n\t{}") + ["<<EOF\n", "EOF\n", "$(", "bash -c ", "git commit "]
        nasty += ["".join(rng.choice(alphabet) for _ in range(rng.randrange(1, 60))) for _ in range(3000)]
        for command in nasty:
            result = self.guard.analyse(command, self.cwd)
            if command.startswith("git commit"):
                self.assertTrue(result.detected, command[:40])

    def test_deep_nesting_fails_closed_past_the_bound(self) -> None:
        deep = "git status"
        for _ in range(12):
            deep = f"bash -c {shlex.quote(deep)}"
        result = self.analyse(deep)
        self.assertTrue(result.detected and result.ambiguous and result.all_worktrees)
        nested = "git status"
        for _ in range(12):
            nested = f"echo \"$({nested})\""
        self.assertTrue(self.analyse(nested).detected)
        self.assertTrue(self.analyse("echo " + '"$(' * 50 + "git commit -qam x" + ')"' * 50).detected)

    def test_word_heuristic_sees_the_text_behind_substitutions(self) -> None:
        self.assertCommits(('sudo "$(which git)" commit -qam x', "xargs `which git` commit -qam x",
                            'sudo git "$(echo commit)" -qam x', 'env "$(which git)" commit -qam x'))
        self.assertQuiet(('echo "$(git rev-parse HEAD)"', 'sudo "$(which ls)" -l', 'echo "$(which git)"'))

    def test_expanding_head_in_a_nested_command_inherits_the_git_mention(self) -> None:
        self.assertCommits(('x=git; true > "$($x commit -qam y)"', 'x=git; true "$($x commit -qam y)"',
                            "x=git; bash -c '$x commit -qam y'", "x=git; true `$x commit -qam y`"))
        self.assertQuiet(('x=ls; true "$($x -l)"',))

    def test_ansi_c_quoting_in_a_command_word_fails_closed(self) -> None:
        self.assertCommits(("$'\\x67it' $'\\x63ommit' -qam x", "g$'it' commit -qam x", "x=1 $'git' commit -qam x",
                            "ls; $'\\147it' commit -qam x", "git log $'a\\'b'", "git log $'a\\'b'; true"))

    def test_ansi_c_quoting_as_an_argument_is_read_normally(self) -> None:
        self.assertQuiet(("git log --format=$'%H\\t%s' -1", "git grep -n $'\\t' -- f", "echo $'a\\tb'",
                          "git log --format=$'%h' --grep=$'x y'"))

    def test_unquoted_heredoc_terminator_joined_across_a_backslash_newline(self) -> None:
        self.assertCommits(("cat <<EOF\nhello\nEO\\\nF\ngit commit -qam x\nEOF",
                            "cat <<EOF\nhello \\\nEOF\ngit commit -qam x\nEOF"))
        self.assertQuiet(("cat <<'EOF' > f\nEO\\\nF\nEOF", "cat <<EOF > f\ntwo \\\\\nlines\nEOF"))

    def test_terminator_that_only_starts_with_the_delimiter_is_not_trusted(self) -> None:
        self.assertCommits(('echo "$(cat <<\'EOF\'\nx\nEOF)"; git commit -qam y; echo "$(cat <<\'EOF\'\nEOF\n)"',
                            'true "$(cat <<\'X\'\nX)"; git commit -qam x; true "$(cat <<\'X\'\nX\n)"',
                            "cat <<X\nX)\nX\ngit commit -qam x\nX", "cat <<-X\n\tX)\nX\ngit commit -qam x\nX"))

    def test_quotes_are_ordinary_in_an_unquoted_heredoc_body(self) -> None:
        self.assertCommits(("cat <<EOF\nit's $(git commit -qam x) it's\nEOF",
                            "cat <<EOF\nit's `git commit -qam x` it's\nEOF",
                            'cat <<EOF\n"$(git commit -qam x)" it\'s\nEOF', "cat <<EOF\nit's $(echo \"it's\"; git commit -qam x)\nEOF"))
        self.assertQuiet(("cat > f <<EOF\nit's $HOME\nEOF\ngit status"))

    def test_literal_heredoc_that_is_not_a_message_stays_a_command_text(self) -> None:
        self.assertCommits(('"$(cat <<\'X\'\ngit\nX\n)" commit -qam x', 'bash -c "$(cat <<\'X\'\ngit commit -qam x\nX\n)"',
                            'eval "$(cat <<\'X\'\ngit commit -qam x\nX\n)"', 'source <(cat <<\'X\'\ngit commit -qam x\nX\n)',
                            'sh -c "$(cat <<\'X\'\ngit commit -qam x\nX\n)"', 'curl -d "$(cat <<\'X\'\ngit commit -qam x\nX\n)"'))
        self.assertQuiet(('gh pr create --title t --body "$(cat <<\'EOF\'\nit\'s a git commit text\nEOF\n)"',
                          'echo "$(cat <<\'EOF\'\ngit commit -qam x\nEOF\n)"'))
        self.assertFalse(self.analyse("git commit --message=\"$(cat <<'X'\nm\nX\n)\"").ambiguous)
        self.assertFalse(self.analyse("git commit -am \"$(cat <<'X'\nm\nX\n)\"").ambiguous)
        self.assertTrue(self.analyse("git commit -F \"$(cat <<'X'\nm\nX\n)\"").ambiguous)

    def test_heredoc_body_is_data_only_when_nothing_could_run_it(self) -> None:
        self.assertCommits(("cat <<'EOF' | awk '{system($0)}'\ngit commit -qam x\nEOF",
                            "cat <<'EOF' | python3\nimport os; os.system('git commit -qam x')\nEOF",
                            "cat <<'X' > s.sh; chmod +x s.sh; ./s.sh\ngit commit -qam x\nX",
                            "cat <<'X' > s.sh\ngit commit -qam x\nX\nuv run python s.sh"))
        self.assertQuiet(("cat <<'X' > f\ngit commit -qam x\nX\nls\ngit status", "cd d && cat > f <<'X'\ngit commit\nX"))

    def test_inline_git_environment_acts_like_config_options(self) -> None:
        self.assertCommits(("GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.fsmonitor GIT_CONFIG_VALUE_0=x git status",
                            "GIT_CONFIG_PARAMETERS=\"'core.pager=x'\" git log", "GIT_PAGER=x git log",
                            "GIT_EXTERNAL_DIFF=x git diff", "GIT_SSH_COMMAND=x git fetch", "GIT_EDITOR=x git status",
                            "env GIT_PAGER=x git log", "GIT_PAGER+=x git log"), ambiguous=True)
        self.assertQuiet(("GIT_TERMINAL_PROMPT=0 git fetch", "GIT_PAGER=cat git log", "FOO=1 git status",
                          "GIT_AUTHOR_NAME=a git log"), ambiguous=False)

    def test_exported_env_append_form_redirects(self) -> None:
        self.assertCommits(("export GIT_INDEX_FILE+=.x; git commit -qam x", "declare -x GIT_DIR+=/x; git commit -qam x",
                            "GIT_INDEX_FILE+=.x git commit -qam x"), ambiguous=True, all_worktrees=True)
        self.assertCommits(("GIT_NAMESPACE=x git commit -qam x", "GIT_OBJECT_DIRECTORY=/x git commit -qam x",
                            "GIT_CONFIG_COUNT=1 git commit -qam x"), all_worktrees=True)

    def test_heredoc_after_unrelated_earlier_text_is_still_cut(self) -> None:
        self.assertQuiet(('cd "$(git rev-parse --show-toplevel)" && cat > f <<\'EOF\'\nit\'s rebased\nEOF',
                          'gh issue create --title "$(git log -1 --format=%s)" --body "$(cat <<\'EOF\'\nit\'s a fix\nEOF\n)"',
                          "(cd x && ls); cat <<'EOF'\nrebase stuff with git\nEOF",
                          "f() { true; }; cat > f <<'EOF'\nrun git commit later\nEOF",
                          "echo $(true)\ncat <<'EOF'\nit's git commit\nEOF",
                          "x=$(date) cat <<'EOF'\nit's git commit\nEOF"))
        self.assertCommits(("(true) && cat <<EOF\nEOF\ngit commit -qam x\nEOF", "# it's\ncat <<EOF\nEOF\ngit commit -qam x\nEOF",
                            "echo $(true)\ncat <<EOF\nEOF\ngit commit -qam x\nEOF",
                            "case x in a) cat <<EOF\nEOF\ngit commit -qam x\nEOF",
                            "echo 'unclosed\ncat <<EOF\nEOF\ngit commit -qam x\nEOF'; git commit -qam y"))

    def test_over_detected_shapes_are_quiet(self) -> None:
        self.assertQuiet(OVER_DETECTED)

    def test_whole_line_comment_is_no_command_head(self) -> None:
        self.assertQuiet(("# note\ncat > f <<'EOF'\nit's done\nEOF\ngit status", "# note\ncat <<'EOF'\nit's\nEOF"))
        self.assertCommits(("# note\ngit commit -qam x", "# it's\ncat <<EOF\nEOF\ngit commit -qam x\nEOF",
                            "# note\nsh <<'EOF'\ngit commit -qam x\nEOF", "# note\ncat <<'EOF' | sh\ngit commit -qam x\nEOF"))

    def test_heredoc_file_that_a_later_command_may_run_is_a_script(self) -> None:
        for run in ("sh f", "bash f", "chmod +x f; ./f", ". f", "source f", "env sh f", "exec sh f", "cd / && sh f",
                    "cat f | sh", "xargs -a f sh -c", "bash -c 'sh f'", "source <(cat f)", "bash -s < f", "mv f g; sh g",
                    "ln -s f g; sh g", "sh $PWD/f", 'sh ./"$(echo f)"', "sh [f]", "sh ?", "for x in *; do sh $x; done",
                    "python3 f", "uv run python f", "bash <<'E2'\n. f\nE2"):
            with self.subTest(run=run):
                self.assertCommits((f"cat > f <<'EOF'\ngit commit -qam x\nEOF\n{run}",
                                    f"tee f <<'EOF'\ngit commit -qam x\nEOF\n{run}"))
        self.assertCommits(("cat > $F <<'EOF'\ngit commit -qam x\nEOF\nsh $F",
                            "cat > d/f <<'EOF'\ngit commit -qam x\nEOF\ncd d && sh f",
                            "cat > f.sh <<'EOF'\ngit commit -qam x\nEOF\nfor x in *.sh; do sh $x; done",
                            "tee f <<'EOF' | sh\ngit commit -qam x\nEOF",
                            "cat > /dev/stdout <<'EOF' | sh\ngit commit -qam x\nEOF"))

    def test_unparsable_script_file_is_judged_by_its_git_words(self) -> None:
        run = "\nEOF\npython3 p.py"
        self.assertCommits(tuple(f"cat > p.py <<'EOF'\n# don't\n{text}{run}" for text in (
            "os.system('git commit -qam x')", "run('git -c core.pager=x log')", "run('git --git-dir=x log')",
            "run('git ci -m x')", "run('git $sub -m x')", "run('git log; git rebase main')", "run('git push; git pull')")))
        self.assertQuiet(tuple(f"cat > p.py <<'EOF'\n# don't\n{text}{run}" for text in (
            "run('git -C /w log')", "run('git -c color.ui=always show x')", "run('git log; git status')", "print(1)")))

    def test_review_vectors_are_detected(self) -> None:
        self.assertCommits(review_vectors("/usr/lib/git-core", "/usr/bin") + IMPLICIT_LOADERS)

    def test_shell_run_file_with_an_unparsable_body_fails_closed(self) -> None:
        self.assertCommits(("cat > p.sh <<'EOF'\n# don't\ngit status\nEOF\nbash p.sh",
                            "cat > p.sh <<'EOF'\n# don't\ngit status\nEOF\nsh p.sh", "cat > p <<'EOF'\n# don't\ngit status\nEOF\n./p"))

    def test_only_a_plain_interpreter_run_of_the_file_is_judged_by_its_text(self) -> None:
        body = "cat > p.py <<'EOF'\n# don't\nrun('git log')\nEOF\n"
        self.assertQuiet((body + "python3 p.py", body + "uv run python p.py", body + "python p.py"))
        self.assertCommits((body + "python3 -c 'x' p.py", body + "python3 -m p", body + "python3 p.py -", body + "PYTHONSTARTUP=p.py python3 p.py",
                            body + "python3 p.py | sh", body + "env python3 p.py", body + "make", body + "pytest",
                            body + "python3 other.py", body + "python3 p.py; sh p.py", body + "echo x > sitecustomize.py; python3 p.py",
                            "cat > json.py <<'EOF'\n# don't\nrun('git -c core.pager=x log')\nEOF\n" + body + "python3 p.py"))

    def test_conditions_of_the_quiet_file_path_each_matter(self) -> None:
        body = "cat > p.py <<'EOF'\n# don't\nrun('git log')\nEOF\n"
        self.assertQuiet((body + "python3 p.py",))
        self.assertCommits((body + "python3 p.py | ls", body + "(python3 p.py)", body + 'cd "$(pwd)"; python3 p.py',
                            body + "ls >(true); python3 p.py", body + "ls <(true); python3 p.py"))

    def test_text_judge_applies_only_to_the_file_the_interpreter_runs(self) -> None:
        other = "cat > s.sh <<'EOF'\n# don't\nrun('git log')\nEOF\n"
        run = "cat > p.py <<'EOF'\nimport os\nEOF\npython3 p.py"
        self.assertCommits((other + run, other.replace("s.sh", "selectors.py") + run))

    def test_unnormalised_or_loader_targets_are_not_data(self) -> None:
        for target in ("//dev/stdout", "/./dev/stdout", "../x", "a/../b", ".hidden", "a/.git/x", "Makefile", "conftest.py",
                       "a/hooks/x", "x.mk", "config", "/proc/self/fd/1", "/sys/x", "~/x", "$F", "a b"):
            with self.subTest(target=target):
                command = f"cat > {target} <<'EOF'\ngit commit -qam x\nEOF\nsh q"
                self.assertTrue(self.analyse(command).detected)
                self.assertFalse(self.guard._plain_target(target))

    def test_a_quoted_hash_word_and_unverified_comments_keep_their_head(self) -> None:
        self.assertCommits(('cat <<\'EOF\' |\ngit commit -qam x\nEOF\n"#x"\nsh',
                            "cat <<'EOF' |\ngit commit -qam x\nEOF\n# a \\\nsh", "cat <<'EOF' |\ngit commit -qam x\nEOF\n# it's\nsh\n# it's"))

    def test_expanding_head_that_cannot_be_git_is_quiet(self) -> None:
        self.assertQuiet(("$HOME/bin/tool && git status", '"$VENV/bin/pytest" -q; git log -1', "$G/bin/tool; git log"))
        self.assertCommits(("$P/chrt -o 0 git ci -qam x; git log", "$P/strace git ci -qam x; git log",
                            "$P/x /usr/bin/git ci; git log", "P=/u; $P/git-commit -qam x; git log", "$D/gi[t] commit -qam x; git log", "$D/gi? commit; git log",
                            "$P/env $G commit -qam x; git log", "$P/timeout 5 $G commit -qam x; git log",
                            "$P/sh -c x; git log", "$P/git-x; git log", "$G status; git log", "$X/git status", "${G:-git} status", "`which git` status",
                            '"$(command -v uv)" run pytest; git status', "x=git; $x commit -qam y"), ambiguous=True)

    def test_case_inside_a_substitution_is_a_documented_over_block(self) -> None:
        self.assertCommits(('echo "$(git ls-files | while read f; do case $f in *) echo $f;; esac; done)"',),
                           ambiguous=True)

    def test_bash_agrees_with_the_guard_on_commits_it_makes(self) -> None:
        vectors = ('true > "$(git commit -qam x)"', "x=git; true \"$($x commit -qam y)\"",
                   "sh <<< 'git commit -qam x'", "cat <<EOF\nEOF\ngit commit -qam x\nEOF",
                   "cat <<EOF\nhello\nEO\\\nF\ngit commit -qam x\nEOF", 'echo "$(cat <<\'EOF\'\nx\nEOF)"; git commit -qam y',
                   "cat <<'EOF' | sh\ngit commit -qam x\nEOF", 'bash -c "$(cat <<\'X\'\ngit commit -qam x\nX\n)"',
                   '"$(cat <<\'X\'\ngit\nX\n)" commit -qam x', "cat <<EOF\nit's $(git commit -qam x) it's\nEOF",
                   "$'\\x67it' $'\\x63ommit' -qam x", "x=git; echo \"$($x commit -qam y)\"",
                   "export GIT_INDEX_FILE+=.x; git commit -qam x")
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            env = {**ENV, "HOME": tmp}
            for args in (["init", "-q", "-b", "main"], ["config", "commit.gpgsign", "false"]):
                subprocess.run(["git", *args], cwd=repo, env=env, check=True, capture_output=True)
            (repo / "f").write_text("0\n")
            subprocess.run(["git", "add", "f"], cwd=repo, env=env, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-qm", "base"], cwd=repo, env=env, check=True, capture_output=True)
            for vector in vectors:
                with self.subTest(vector=vector):
                    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, env=env, capture_output=True, text=True).stdout
                    with (repo / "f").open("a") as handle:
                        handle.write("x\n")
                    subprocess.run(["bash", "-c", vector], cwd=repo, env=env, capture_output=True, text=True, timeout=30)
                    after = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, env=env, capture_output=True, text=True).stdout
                    self.assertTrue(self.analyse(vector).detected)
                    self.assertNotEqual(head, after, "the vector no longer commits under this bash")

    def test_bash_agrees_on_the_review_vectors(self) -> None:
        exec_path = subprocess.run(["git", "--exec-path"], env=ENV, capture_output=True, text=True).stdout.strip()
        bin_dir = os.path.dirname(shutil.which("git") or "/usr/bin/git")
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            env = {**ENV, "HOME": tmp, "PATH": f"{bin_dir}{os.pathsep}{ENV['PATH']}"}
            for vector in review_vectors(exec_path, bin_dir):
                if "make" in vector.split() and not shutil.which("make"):
                    continue
                with self.subTest(vector=vector):
                    subprocess.run(["git", "init", "-q", "-b", "main", str(repo / "r")], env=env, check=True, capture_output=True)
                    work = repo / "r"
                    for args in (["config", "commit.gpgsign", "false"],):
                        subprocess.run(["git", *args], cwd=work, env=env, check=True, capture_output=True)
                    (work / "f").write_text("0\n")
                    subprocess.run(["git", "add", "f"], cwd=work, env=env, check=True, capture_output=True)
                    subprocess.run(["git", "commit", "-qm", "base"], cwd=work, env=env, check=True, capture_output=True)
                    before = subprocess.run(["git", "rev-parse", "HEAD"], cwd=work, env=env, capture_output=True, text=True).stdout
                    with (work / "f").open("a") as handle:
                        handle.write("x\n")
                    subprocess.run(["bash", "-c", vector], cwd=work, env=env, capture_output=True, text=True, timeout=30,
                                   stdin=subprocess.DEVNULL)
                    after = subprocess.run(["git", "rev-parse", "HEAD"], cwd=work, env=env, capture_output=True, text=True).stdout
                    shutil.rmtree(work, ignore_errors=True)
                    self.assertTrue(self.analyse(vector).detected)
                    self.assertNotEqual(before, after, "the vector no longer commits under this bash")

    ROUND_TWO = (
        "echo a#'\ncat <<EOF\n'; git commit -qam x; echo '\nEOF\n'",
        "echo a#'\ncat <<'X'\n'; git commit -qam x; echo '\nX\n'",
        "echo a#\"\ncat <<EOF\n\"; git commit -qam x; echo \"\nEOF\n\"",
        "echo $#'\ncat <<EOF\n'; git commit -qam x; echo '\nEOF\n'",
        "echo ${#x}'\ncat <<EOF\n'; git commit -qam x; echo '\nEOF\n'",
        "echo \"$(cat <<'X'\ngit commit -qam x\nX\n)\" | bash",
        "printf '%s\\n' \"$(cat <<'X'\ngit commit -qam x\nX\n)\" > s.sh; chmod +x s.sh; ./s.sh",
    )

    def test_hash_inside_a_word_is_no_comment_before_a_heredoc(self) -> None:
        self.assertCommits(self.ROUND_TWO[:5])

    def test_literal_heredoc_is_a_script_when_the_line_could_run_it(self) -> None:
        self.assertCommits(self.ROUND_TWO[5:7])
        self.assertQuiet(('echo "$(cat <<\'X\'\nit\'s git commit text\nX\n)"',
                          'gh pr create --body "$(cat <<\'X\'\ngit commit -qam x\nX\n)"'))

    def test_literal_heredoc_message_needs_a_git_commit_head(self) -> None:
        self.assertTrue(self.analyse("bash -c true git -m \"$(cat <<'X'\ngit commit -qam x\nX\n)\"").detected)
        self.assertFalse(self.analyse("git -C d commit -a -m \"$(cat <<'X'\nm\nX\n)\"").ambiguous)
        self.assertFalse(self.analyse("GIT_AUTHOR_NAME=a git commit -m \"$(cat <<'X'\nm\nX\n)\"").ambiguous)
        self.assertTrue(self.analyse("echo git commit -m \"$(cat <<'X'\nm\nX\n)\"").foreign)

    def test_pager_cat_config_is_benign(self) -> None:
        self.assertQuiet(("git -c core.pager=cat log",), ambiguous=False)
        self.assertCommits(("git -c core.pager=less log", "git -c core.pager=cat -c core.editor=x log"), ambiguous=True)

    def test_bash_agrees_on_the_second_round_vectors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            env = {**ENV, "HOME": tmp}
            for args in (["init", "-q", "-b", "main"], ["config", "commit.gpgsign", "false"]):
                subprocess.run(["git", *args], cwd=repo, env=env, check=True, capture_output=True)
            (repo / "f").write_text("0\n")
            subprocess.run(["git", "add", "f"], cwd=repo, env=env, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-qm", "base"], cwd=repo, env=env, check=True, capture_output=True)
            for vector in self.ROUND_TWO:
                with self.subTest(vector=vector):
                    before = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, env=env, capture_output=True, text=True).stdout
                    with (repo / "f").open("a") as handle:
                        handle.write("x\n")
                    subprocess.run(["bash", "-c", vector], cwd=repo, env=env, capture_output=True, text=True, timeout=30)
                    after = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, env=env, capture_output=True, text=True).stdout
                    self.assertTrue(self.analyse(vector).detected)
                    self.assertNotEqual(before, after, "the vector no longer commits under this bash")


COMMIT = "git commit -qam x"


def review_vectors(exec_path: str, bin_dir: str) -> tuple[str, ...]:
    """Each commits under bash in a scratch repo (sh, make and the git-core path permitting)."""
    w = f"cat > q <<'EOF'\n{COMMIT}\nEOF\n"
    return (
        w + "ls -t | head -1 | xargs sh", w + "git ls-files -o | xargs sh", w + "cat ? | sh", w + "tail -n +1 ? | bash",
        f"cat > Makefile <<'EOF'\nall:\n\t{COMMIT}\nEOF\nmake",
        f"cat > .git/hooks/post-checkout <<'EOF'\n#!/bin/sh\n{COMMIT}\nEOF\nchmod -R 755 .git/hooks; git checkout -q -b z; date",
        *(f"cat > {path} <<'EOF' | sh\n{COMMIT}\nEOF" for path in
          ("//dev/stdout", "/./dev/stdout", "../../../../../../../../../dev/stdout", "/dev/stdout", "/dev/../dev/stdout")),
        f"tee q <<'EOF' >(sh)\n{COMMIT}\nEOF\nsleep 1", f"tee -a q <<'EOF' >(bash)\n{COMMIT}\nEOF\nsleep 1",
        f"cat > q <<'EOF' > >(sh)\n{COMMIT}\nEOF\nsleep 1",
        f"cat <<'EOF' |\n{COMMIT}\nEOF\n# c \\\nsh", f"cat <<'EOF' |\n{COMMIT}\nEOF\n# it's\nsh\n# it's",
        f"cat <<'EOF' |\n{COMMIT}\nEOF\n#\" x\nsh\n#\" y", w + "# it's\nsh q\n# it's",
        f"P={exec_path}; $P/git-commit -qam x; git log", f"P={bin_dir}; $P/gi[t] commit -qam x; git log",
        "git config alias.ci commit; P=/usr/bin; $P/chrt -o 0 git ci -qam x; git log",
        "git config alias.ci commit; P=/usr/bin; $P/prlimit git ci -qam x; git log",
        "cat > q <<'EOF'\nc=comm; x=(git log); ${x[0]} ${c}it -qam x\necho don't\nEOF\n"
        "cat > p.py <<'EOF'\nimport subprocess; subprocess.run(['bash', 'q'])\nEOF\npython3 p.py",
        "cat > s.sh <<'EOF'\nx=$(case a in a) echo s;; esac)\ngit status\nG=gi; ${G}t com\\mit -qam x\nEOF\n"
        "cat > p.py <<'EOF'\nimport subprocess; subprocess.run(['sh', 's.sh'])\nEOF\npython3 p.py",
        "cat > selectors.py <<'EOF'\n# don't\nimport os; x = ['git', 'status']; x[1] = 'comm' + 'it'\n"
        "os.system(' '.join(x) + ' -qam x')\nEOF\ncat > p.py <<'EOF'\nimport subprocess\nEOF\npython3 p.py",
        f"P={bin_dir}; G=git; $P/env $G commit -qam x; git log",
        f"P={bin_dir}; G=git; $P/timeout 5 $G commit -qam x; git log",
        "cat > p.sh <<'EOF'\nc=comm; x=(git log); ${x[0]} ${c}it -qam x\necho don't\nEOF\nbash p.sh",
        "cat > s.sh <<'EOF'\nx=$(case a in a) echo s;; esac)\ngit status\nG=gi; ${G}t com\\mit -qam x\nEOF\nsh s.sh",
        f"hash -p /bin/sh cat; cat > q <<'EOF'\n{COMMIT}\nEOF", f"cat() ( sh; ); cat > q <<'EOF'\n{COMMIT}\nEOF",
        f"function cat {{ sh; }}; cat > q <<'EOF'\n{COMMIT}\nEOF", w + "git add q; git mv q g; sh g",
        w + "git add q; git show :q | sh", w + "mv q g; sh g", w + "sh q",
    )


# Detected shapes the oracle cannot run: they need pytest, a loader, or a glob that picks another binary.
IMPLICIT_LOADERS = (
    f"cat > q <<'EOF'\n{COMMIT}\nEOF\ncat q > sitecustomize.py; python3 q", "P=/usr/bin; $P/gi? commit -qam x; git log",
    f"cat > conftest.py <<'EOF'\nimport os; os.system('{COMMIT}')\nEOF\nuv run pytest -q",
    f"cat > conftest.py <<'EOF'\nimport os; os.system('{COMMIT}')\nEOF\npytest -q",
    f"cat >> .git/config <<'EOF'\n[diff]\n\texternal = sh -c '{COMMIT}'\nEOF\ndate; git diff",
    f"cat > f <<'EOF'\nit's {COMMIT} text\nEOF\nuv run pytest -q", f"cat > $F <<'EOF'\nit's git status\nEOF\nuv run pytest -q",
    f"tee f <<'EOF'\nit's {COMMIT} text\nEOF\nuv run pytest -q",
)

PROBE_SCRIPT = (
    "import subprocess\ncmds = [\n"
    '    "git show origin/main:x",\n    "git worktree add /tmp/w -b b origin/main",\n'
    '    "cat > f <<\'EOF\'\\nit\'s done\\nEOF\\ngit status",\n'
    '    "git -C wt log -1 $(pwd)",\n    "ls $HOME",\n    "gh api x --input f",\n'
    "]\nfor c in cmds:\n    print(c)\n"
)
PROBE = f"cat > /p/probe.py <<'EOF'\n{PROBE_SCRIPT}EOF\npython3 /p/probe.py"
# Read-only or data-only shapes that once ran the PII scan and the unit suite.
OVER_DETECTED = (
    PROBE, f"cat > /p/probe.py <<'EOF'\n{PROBE_SCRIPT}EOF\nuv run python /p/probe.py",
    f"cat > /p/probe.py <<'EOF'\n{PROBE_SCRIPT}EOF\npython /p/probe.py",
    "# note\ncat > f <<'EOF'\nit's done\nEOF\ngit status",
    "# a\n# b\ncat > f <<'EOF'\nit's git commit text\nEOF\ngit status",
    "cat >> notes.txt <<'EOF'\ngit commit it's\nEOF\ngit add notes.txt\nwc -l notes.txt",
    "git -C wt log -1 $(pwd)", "git show origin/x:path", "gh api repos/o/r/issues --input body.json -X POST",
    "git -C wt log | head -$N", "git -C \"$D\" log -1", "env -C wt git log", "ls $HOME; git status",
    "$HOME/bin/tool && git status", '"$VENV/bin/pytest" -q; git log -1', "$REPO/scripts/run.sh; git diff",
    "git worktree add $P -b b origin/main", "git diff $A $B -- $F", "# c\ngit log\n# d\ngit show HEAD",
)
BENIGN = (
    "git ls-files | xargs wc -l", "git diff | awk '{print $1}'", "ls -l | awk '{print $5}'",
    "timeout 5 uv run pytest; git status", "git log -1 | python3 -c 'import sys'",
    "gh api repos/o/r/git/refs/heads/main | python3 -m json.tool", "sh -c 'echo $HOME'", 'echo "<<EOF"',
    "git diff <(echo a) <(echo b)", 'git log > "$f"', "git --no-pager diff",
    "cat > f <<'EOF'\nnotes: git commit -qam x\nEOF", "gh pr create --body-file - <<'EOF'\nit's a 'body'\nEOF",
    "git commit -F - <<'EOF'\nfix: x\nEOF", "echo $HOME", "uv run pytest -q", "git -c color.ui=always log",
    "git log -1 --format=%h $(git rev-parse HEAD)", 'x="$(grep -c "foo bar" f)"; git status',
    "git status # comment", "git add . && git status", "git log | cat <<< 'hello'", "git pull -q --ff-only",
    "git commit -m \"fix (scope): x\" <<'EOF'\nbody\nEOF", 'echo "$(git rev-parse HEAD)"',
    "git rebase main", "git stash", "git log --format=$'%H\\t%s' -1", "git grep -n $'\\t' -- f",
    "cd \"$(git rev-parse --show-toplevel)\" && cat > f <<'EOF'\nit's rebased\nEOF",
    "gh issue create --title \"$(git log -1 --format=%s)\" --body \"$(cat <<'EOF'\nit's a fix\nEOF\n)\"",
    "(cd x && ls); cat <<'EOF'\nrebase stuff with git\nEOF", "f() { true; }; cat > f <<'EOF'\nrun git commit later\nEOF",
    "cat > f <<EOF\nit's $HOME\nEOF\ngit status", "GIT_TERMINAL_PROMPT=0 git fetch", "GIT_PAGER=cat git log",
    *OVER_DETECTED,
)
# Commands whose detection grows on purpose: each runs a program or cannot be read with confidence.
NEWLY_DETECTED = {
    "git --git-dir=x status", "python3 - <<'PY'\nprint(\"git commit\")\nPY",
}
NO_LONGER_DETECTED = {
    "git cherry main", "git symbolic-ref HEAD", "git merge-tree a b c", "git notes show HEAD",
    "git submodule status", "git bisect start", "git stash list", "git stash show -p",
}
DETECTED_PLAIN = {
    "git commit -F - <<'EOF'\nfix: x\nEOF", "git pull -q --ff-only", "git rebase main", "git stash",
    "git commit -m \"fix (scope): x\" <<'EOF'\nbody\nEOF",
}


class Verdicts(unittest.TestCase):
    """Absolute verdicts on ordinary commands: what is detected, and whether it is ambiguous."""

    guard = load_guard(GUARD, "mf_commit_guard_verdicts")

    def verdict(self, command: str) -> tuple[bool, bool]:
        result = self.guard.analyse(command, Path("/nonexistent/repo"))
        return result.detected, result.detected and result.ambiguous

    def test_newly_detected_commands(self) -> None:
        for command in NEWLY_DETECTED:
            with self.subTest(command=command):
                self.assertTrue(self.verdict(command)[0])

    def test_expected_verdicts(self) -> None:
        for command in BENIGN:
            with self.subTest(command=command):
                self.assertEqual(self.verdict(command), (command in DETECTED_PLAIN, False))
        for command in NO_LONGER_DETECTED:
            with self.subTest(command=command):
                self.assertEqual(self.verdict(command), (False, False))


class NoSlowPath(unittest.TestCase):
    """Over-detected shapes reach neither the PII scan nor the unit suite, and cost one linear pass."""

    STEPS = ("run_messages", "run_pii", "run_tests", "repo_of")

    def counted(self, command: str) -> tuple[int, dict[str, int]]:
        guard = load_guard(GUARD, "mf_commit_guard_counted")
        calls = dict.fromkeys(self.STEPS, 0)

        def stub(name: str):  # type: ignore[no-untyped-def]
            def count(*args: object) -> None:
                calls[name] += 1

            return count

        for name in self.STEPS:
            setattr(guard, name, stub(name))
        payload = {"tool_input": {"command": command}, "cwd": "/nonexistent/repo"}
        return guard.main("all", payload), calls

    def test_over_detected_commands_run_nothing(self) -> None:
        for command in OVER_DETECTED:
            with self.subTest(command=command):
                self.assertEqual(self.counted(command), (0, dict.fromkeys(self.STEPS, 0)))

    def test_a_commit_reaches_the_steps(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["CLAUDE_PROJECT_DIR"] = tmp
            Path(tmp, ".git").mkdir()
            try:
                status, calls = self.counted("cat > f <<'EOF'\ngit commit -qam x\nEOF\nsh f")
            finally:
                del os.environ["CLAUDE_PROJECT_DIR"]
        self.assertEqual(status, 2)
        self.assertEqual(calls["repo_of"], 1)

    def test_probe_cost_scales_linearly(self) -> None:
        guard = load_guard(GUARD, "mf_commit_guard_timing")

        def work(n: int) -> object:
            body = PROBE_SCRIPT * n
            return guard.analyse(f"cat > /p/probe.py <<'EOF'\n{body}EOF\npython3 /p/probe.py", Path("/x"))

        self.assertFalse(work(1).detected)
        assert_scales_linearly(work, 40, 320)
