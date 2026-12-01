#!/usr/bin/env python3
"""PreToolUse(Bash) guard: a command with a standalone `merge` word must be exactly one form.

Exit 2 denies. Anything without that word is not this hook's concern.
"""

from __future__ import annotations

import json
import re
import sys

DENY = "Blocked: the only allowed merge is `gh pr merge <n> --rebase --match-head-commit <sha>`."
MERGE_WORD = re.compile(r"(?<![\w-])merge(?![\w-])|mergePullRequest")
ALLOWED = re.compile(r"gh pr merge [0-9]+ --rebase --match-head-commit [0-9a-f]{40}")


def violates(command: str) -> bool:
    command = command.strip()
    return MERGE_WORD.search(command) is not None and ALLOWED.fullmatch(command) is None


if __name__ == "__main__":
    raw = sys.stdin.read()
    try:
        data = json.loads(raw)
        command = str(
            ((data.get("tool_input") or {}) if isinstance(data, dict) else {}).get("command") or ""
        )
    except (ValueError, AttributeError):
        sys.exit(2 if MERGE_WORD.search(raw) else 0)
    try:
        blocked = violates(command)
    except Exception as exc:
        print(f"merge_guard: internal error {exc.__class__.__name__}", file=sys.stderr)
        sys.exit(2 if MERGE_WORD.search(command) else 0)
    if blocked:
        print(DENY, file=sys.stderr)
    sys.exit(2 if blocked else 0)
