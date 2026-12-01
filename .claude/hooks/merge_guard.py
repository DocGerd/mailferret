#!/usr/bin/env python3
"""PreToolUse(Bash) guard: a command mentioning `gh` and `merge` must be exactly one pinned form.

Stops accidental unpinned or `--admin` merges; it does not stop deliberate obfuscation.
The server-side ruleset enforces CI and thread resolution.
Exit 2 denies. Commands without a `gh` word or a merge API path are not this hook's concern.
"""

from __future__ import annotations

import json
import re
import sys

DENY = (
    "Blocked: the only allowed merge is `gh pr merge <n> --rebase --match-head-commit <sha>`. "
    "A body quoting the command must be passed with --body-file."
)
GH_WORD = re.compile(r"(?<![\w-])gh(?![\w-])", re.I)
MERGE_API = re.compile(r"pulls/[^/\s]+/merge|mergePullRequest")
MERGE_WORD = re.compile(r"(?<![\w-])merge(?![\w-])|mergePullRequest")
ALLOWED = re.compile(r"gh pr merge [0-9]+ --rebase --match-head-commit [0-9a-f]{40}")


def violates(command: str) -> bool:
    command = command.strip()
    if GH_WORD.search(command) is None and MERGE_API.search(command) is None:
        return False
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
