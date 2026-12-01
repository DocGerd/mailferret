""".claude/hooks/merge_guard.py: only the exact pinned `gh pr merge` form may mention merge."""

from __future__ import annotations

import json
import subprocess
import sys
import unittest

from .support import REPO

GUARD = REPO / ".claude" / "hooks" / "merge_guard.py"
SHA = "0123456789abcdef0123456789abcdef01234567"
EXACT = f"gh pr merge 12 --rebase --match-head-commit {SHA}"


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
            self.assertIn("gh pr merge <n> --rebase --match-head-commit <sha>", res.stderr)

    def test_exact_form_passes(self) -> None:
        self.allowed(EXACT)
        self.allowed(f"  {EXACT}\n")

    def test_no_standalone_merge_word_not_concerned(self) -> None:
        for command in (
            "git add .claude/hooks/merge_guard.py",
            "gh pr view 1 --json mergeable_state",
            "git log --merges",
            "git merge-base main HEAD",
            "git merge-base a b",
            "git merge main",
            'git commit -m "merge guard"',
            "git status",
            "",
        ):
            self.allowed(command)

    def test_pin_variants_denied(self) -> None:
        for command in (
            "gh pr merge 12 --rebase",
            "gh pr merge 12 --rebase --match-head-commit",
            "gh pr merge 12 --rebase --match-head-commit ''",
            "gh pr merge 12 --rebase --match-head-commit abc123",
            f"gh pr merge 12 --rebase --match-head-commit {SHA[:-1]}",
            f"gh pr merge 12 --rebase --match-head-commit {SHA}0",
            f"gh pr merge 12 --rebase --match-head-commit {SHA} --match-head-commit {SHA}",
            "gh pr merge 12 --rebase --match-head-commit $SHA",
            f"gh pr merge 12 --rebase --match-head-commit={SHA}",
        ):
            self.denied(command)

    def test_flags_denied(self) -> None:
        for command in (
            f"gh pr merge 12 --admin --rebase --match-head-commit {SHA}",
            f"gh pr merge 12 --rebase --match-head-commit {SHA} --admin",
            f"gh pr merge 12 --squash --match-head-commit {SHA}",
            f"gh pr merge 12 --merge --match-head-commit {SHA}",
            f"gh pr merge 12 --rebase --match-head-commit {SHA} --delete-branch",
            f"gh -R o/r pr merge 12 --rebase --match-head-commit {SHA}",
            f"gh pr -R o/r merge 12 --rebase --match-head-commit {SHA}",
            f"gh pr merge 12 -R o/r --rebase --match-head-commit {SHA}",
            f"gh pr merge 12 --rebase --match-head-commit {SHA} -R o/r",
        ):
            self.denied(command)

    def test_indirection_denied(self) -> None:
        for command in (
            f"bash -lc '{EXACT}'",
            f"sh -c '{EXACT}'",
            f"eval '{EXACT}'",
            f"echo `{EXACT}`",
            f"echo $({EXACT})",
            f"env {EXACT}",
            f"timeout 60 {EXACT}",
            f"FOO=1 {EXACT}",
            f"G=gh; $G pr merge 12 --rebase --match-head-commit {SHA}",
            f"echo pr merge 12 | xargs gh",
            f"cd x && {EXACT}",
            f"{EXACT}; {EXACT}",
        ):
            self.denied(command)

    def test_api_and_alias_denied(self) -> None:
        for command in (
            "gh api -X PUT repos/o/r/pulls/12/merge",
            f"gh api -X PUT repos/o/r/pulls/12/merge -f sha={SHA}",
            "X=1; gh api -F sha=$X -X PUT repos/o/r/pulls/1/merge",
            "gh api graphql -f query='mutation{mergePullRequest(input:{pullRequestId:\"x\"}){a}}'",
            "gh alias set m 'pr merge'",
            'gh pr create --body "... gh pr merge 1 ..."',
            "xargs gh pr merge 1",
            "gh pr merge 1 --admin --rebase",
            "curl -X PUT https://api.github.com/repos/o/r/pulls/1/merge",
            "curl -X PUT https://api.github.com/repos/o/r/pulls/$N/merge",
            "GH pr merge 12 --admin",
            "GH pr merge 12 --rebase",
        ):
            self.denied(command)

    def test_heredocs_denied(self) -> None:
        self.denied(f"python3 - <<'EOF'\nimport subprocess\nsubprocess.run(['gh','pr','merge','1'])\nEOF")
        self.denied("perl <<'EOF'\nsystem('gh pr merge 1');\nEOF")
        self.denied(f"gh pr comment 5 --body-file - <<'EOF'\n{EXACT}\nEOF")

    def test_malformed_input(self) -> None:
        self.assertEqual(guard(raw="not json gh pr merge 1").returncode, 2)
        self.assertEqual(guard(raw="not json at all").returncode, 0)
        self.assertEqual(guard(raw="[]").returncode, 0)
        self.assertEqual(guard(command="gh pr merge 1 'unterminated").returncode, 2)


if __name__ == "__main__":
    unittest.main()
