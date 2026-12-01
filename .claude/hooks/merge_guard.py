#!/usr/bin/env python3
"""PreToolUse(Bash) guard: `gh pr merge` needs `--match-head-commit <sha>` and never `--admin`.

Exit 2 denies. A command that mentions `gh` and `merge` but cannot be parsed is denied;
anything else passes.
"""

from __future__ import annotations

import json
import os
import re
import sys

from commit_guard import SHELLS, segments

DENY = (
    "Blocked: merge with `gh pr merge <n> --rebase --match-head-commit <sha>` and without --admin."
)
MENTIONS = re.compile(r"\bgh\b.*\bmerge\b", re.S)


def violates(command: str) -> bool:
    parsed = segments(command.replace("\\\n", " "))
    if parsed is None:
        return MENTIONS.search(command) is not None
    for tokens in parsed[0]:
        if (
            tokens[0] in SHELLS
            and "-c" in tokens[1:-1]
            and violates(tokens[tokens.index("-c") + 1])
        ):
            return True
        for i in range(len(tokens) - 2):
            if os.path.basename(tokens[i]) in ("gh", "gh.exe") and tokens[i + 1 : i + 3] == [
                "pr",
                "merge",
            ]:
                rest = tokens[i + 3 :]
                admin = any(t == "--admin" or t.startswith("--admin=") for t in rest)
                pinned = any(
                    t.startswith("--match-head-commit=")
                    and len(t) > 20
                    or t == "--match-head-commit"
                    and k + 1 < len(rest)
                    for k, t in enumerate(rest)
                )
                if admin or not pinned:
                    return True
    return False


if __name__ == "__main__":
    raw = sys.stdin.read()
    try:
        data = json.loads(raw)
        command = str(
            ((data.get("tool_input") or {}) if isinstance(data, dict) else {}).get("command") or ""
        )
    except (ValueError, AttributeError):
        sys.exit(2 if MENTIONS.search(raw) else 0)
    try:
        blocked = violates(command)
    except Exception as exc:
        print(f"merge_guard: internal error {exc.__class__.__name__}", file=sys.stderr)
        sys.exit(2 if MENTIONS.search(command) else 0)
    if blocked:
        print(DENY, file=sys.stderr)
    sys.exit(2 if blocked else 0)
