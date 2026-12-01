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

    def test_malformed_input(self) -> None:
        self.assertEqual(guard(raw="not json gh pr merge 1").returncode, 2)
        self.assertEqual(guard(raw="not json at all").returncode, 0)
        self.assertEqual(guard(raw="[]").returncode, 0)
        self.assertEqual(guard(command="gh pr merge 1 'unterminated").returncode, 2)
        self.assertEqual(guard(command="echo 'unterminated").returncode, 0)


if __name__ == "__main__":
    unittest.main()
