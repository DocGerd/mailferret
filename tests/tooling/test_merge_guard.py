""".claude/hooks/merge_guard.py: `gh pr merge` needs --match-head-commit and never --admin."""

from __future__ import annotations

import json
import subprocess
import sys
import unittest

from .support import REPO

GUARD = REPO / ".claude" / "hooks" / "merge_guard.py"
SHA = "0123456789abcdef0123456789abcdef01234567"


def guard(command: str | None = None, raw: str | None = None) -> subprocess.CompletedProcess[str]:
    payload = raw if raw is not None else json.dumps({"tool_input": {"command": command}})
    return subprocess.run(
        [sys.executable, str(GUARD)], input=payload, capture_output=True, text=True, timeout=30
    )


class MergeGuard(unittest.TestCase):
    def allowed(self, command: str) -> None:
        with self.subTest(command=command):
            self.assertEqual(guard(command).returncode, 0)

    def denied(self, command: str) -> None:
        with self.subTest(command=command):
            res = guard(command)
            self.assertEqual(res.returncode, 2)
            self.assertIn("--match-head-commit", res.stderr)

    def test_pinned_merge_passes(self) -> None:
        self.allowed(f"gh pr merge 12 --rebase --match-head-commit {SHA}")
        self.allowed(f"gh pr merge 12 --match-head-commit={SHA} --rebase")

    def test_missing_flag_denied(self) -> None:
        self.denied("gh pr merge 12 --rebase")
        self.denied("gh pr merge 12 --rebase --match-head-commit")
        self.denied("gh pr merge 12 --rebase --match-head-commit=")

    def test_admin_denied(self) -> None:
        self.denied(f"gh pr merge 12 --admin --rebase --match-head-commit {SHA}")
        self.denied(f"gh pr merge 12 --rebase --match-head-commit {SHA} --admin")
        self.denied("gh pr merge 12 --admin")

    def test_other_commands_pass(self) -> None:
        for command in (
            "git status",
            "git merge main",
            "gh pr view 12",
            "gh pr list --state open",
            "gh pr checks 12",
            "gh issue list",
            'git commit -m "gh pr merge 1"',
            "echo 'gh pr merge 1'",
            "",
            "ls && pwd",
        ):
            self.allowed(command)

    def test_embedded_in_longer_command(self) -> None:
        self.denied("git -C /tmp/x status && gh pr merge 12 --rebase")
        self.denied("cd /tmp/x; gh pr merge 12 --rebase")
        self.denied("FOO=1 /usr/bin/gh pr merge 12 --rebase")
        self.denied("bash -c 'gh pr merge 12 --rebase'")
        self.denied("timeout 60 gh pr merge 12 --rebase")
        self.allowed(f"git -C /tmp/x log -1 && gh pr merge 12 --rebase --match-head-commit {SHA}")

    def test_gh_options_before_subcommand(self) -> None:
        for command in (
            "gh -R o/r pr merge 12 --admin",
            "gh --repo o/r pr merge 12 --rebase",
            "gh pr --repo=o/r merge 12 --admin",
            "gh -Ro/r pr merge 12 --rebase",
        ):
            self.denied(command)
        self.allowed(f"gh -R o/r pr merge 12 --rebase --match-head-commit {SHA}")

    def test_pin_must_be_literal_sha(self) -> None:
        for pin in ("''", '""', '"$SHA"', "$SHA", "x", "HEAD", "abc123", f"$(git rev-parse HEAD)"):
            self.denied(f"gh pr merge 1 --rebase --match-head-commit {pin}")
            self.denied(f"gh pr merge 1 --rebase --match-head-commit={pin}")
        self.denied(f"gh pr merge 1 --rebase --match-head-commit {SHA}0")

    def test_nested_and_indirect_denied(self) -> None:
        for command in (
            "sh -lc 'gh pr merge 12 --admin'",
            "bash -ec 'gh pr merge 12 --rebase'",
            "eval 'gh pr merge 12 --admin'",
            "echo `gh pr merge 12 --admin`",
            'echo "$(gh pr merge 12 --admin)"',
            "timeout 60 bash -c 'gh pr merge 1 --rebase'",
            "env bash -c 'gh pr merge 1 --rebase'",
            "FOO=1 bash -c 'gh pr merge 1 --rebase'",
            "/bin/bash -lc 'gh pr merge 1 --rebase'",
            "gh${IFS}pr merge 1 --rebase",
            "bash -c 'gh -R o/r pr merge 1 --rebase'",
        ):
            self.denied(command)
        self.allowed(f"bash -lc 'gh pr merge 1 --rebase --match-head-commit {SHA}'")

    def test_expansion_and_stdin_fed_denied(self) -> None:
        for command in (
            "G=gh; $G pr merge 1 --rebase",
            "G=g; ${G}h pr merge 1 --rebase",
            "gh $(echo pr merge) 1 --rebase",
            "gh pr $(echo merge) 1 --rebase",
            "echo pr merge 1 --rebase | xargs gh",
            "G=gh; $G pr merge 12 --admin",
            '"$GH" pr merge 12 --admin',
            "echo `gh pr merge 1 --rebase`",
            "N=1; gh api -X PUT repos/o/r/pulls/$N/merge",
            'gh api -X PUT "repos/o/r/pulls/${N}/merge"',
        ):
            self.denied(command)

    def test_pin_is_the_flags_own_value(self) -> None:
        for command in (
            f"gh pr merge 1 --rebase --match-head-commit {SHA} --match-head-commit ''",
            f"gh pr merge 1 --rebase --match-head-commit={SHA} --match-head-commit=",
            f"gh pr merge 1 --rebase --match-head-commit {SHA} --match-head-commit {SHA}",
            f"gh pr merge 1 --rebase --body 'x --match-head-commit {SHA}'",
            f"gh pr merge 1 --rebase -b '--match-head-commit {SHA}'",
            f"gh pr merge 1 --rebase -b --match-head-commit {SHA}",
            f"gh api -X PUT repos/o/r/pulls/12/merge -f 'commit_message=sha {SHA}'",
            f"gh api -X PUT repos/o/r/pulls/12/merge -f sha={SHA} -f sha=",
            f"gh api -X PUT repos/o/r/pulls/12/merge -f body=sha={SHA}",
        ):
            self.denied(command)

    def test_every_merge_in_a_command_is_checked(self) -> None:
        pinned = f"gh pr merge 12 --rebase --match-head-commit {SHA}"
        self.denied(f"sh -c 'gh pr merge 13 --rebase; {pinned}'")
        self.denied(f"{pinned}; gh pr merge 13 --rebase")
        self.denied(f"gh pr merge 13 --rebase && {pinned}")
        self.allowed(f"{pinned} && {pinned}")

    def test_which_gh_passes(self) -> None:
        self.allowed("which gh")
        self.allowed("command -v gh")

    def test_heredoc(self) -> None:
        self.allowed("gh pr comment 5 --body-file - <<'EOF'\ngh pr merge 5 --rebase\nEOF")
        self.denied("bash <<'EOF'\ngh pr merge 5 --rebase\nEOF")
        self.denied("cat <<EOF | sh\ngh pr merge 5 --rebase\nEOF")
        self.denied("gh pr comment 5 -F - <<'EOF'\nx\nEOF\ngh pr merge 5 --rebase")

    def test_api_merge(self) -> None:
        self.denied("gh api -X PUT repos/o/r/pulls/12/merge")
        self.denied("gh api -X PUT repos/o/r/pulls/12/merge -f sha=abc")
        self.denied(
            "gh api graphql -f query='mutation{mergePullRequest(input:{pullRequestId:\"x\"}){clientMutationId}}'"
        )
        self.allowed(f"gh api -X PUT repos/o/r/pulls/12/merge -f sha={SHA}")
        self.allowed(
            f'gh api graphql -f query=\'mutation{{mergePullRequest(input:{{pullRequestId:"x",expectedHeadOid:"{SHA}"}}){{clientMutationId}}}}\''
        )
        self.allowed("gh api repos/o/r/pulls/12")

    def test_malformed_input(self) -> None:
        self.assertEqual(guard(raw="not json gh pr merge 1").returncode, 2)
        self.assertEqual(guard(raw="not json at all").returncode, 0)
        self.assertEqual(guard(raw="[]").returncode, 0)
        self.assertEqual(guard(command="gh pr merge 1 'unterminated").returncode, 2)
        self.assertEqual(guard(command="echo 'unterminated").returncode, 0)


if __name__ == "__main__":
    unittest.main()
