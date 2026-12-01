#!/usr/bin/env python3
"""PreToolUse(Bash) guard: `gh pr merge` needs `--match-head-commit <sha>` and never `--admin`.

Exit 2 denies. The pin must be a literal 40-hex SHA. A command that mentions `gh` and `merge`
but cannot be parsed is denied; anything else passes.
"""

from __future__ import annotations

import json
import os
import re
import sys

from commit_guard import HEREDOC, SHELLS, segments

DENY = (
    "Blocked: merge with `gh pr merge <n> --rebase --match-head-commit <sha>` and without --admin."
)
MENTIONS = re.compile(r"\bgh\b.*\b(?:merge|mergePullRequest)\b", re.S)


LOOSE = re.compile(r"\bgh(?:\.exe)?\b.*?\bpr\b.*?\bmerge\b")
LOOSE_API = re.compile(r"\bgh(?:\.exe)?\b.*?\bapi\b")
PIN = re.compile(r"(?:^|\s)--match-head-commit[= ][0-9a-f]{40}(?=\s|$)")
API_MERGE = re.compile(r"pulls/\d+/merge|mergePullRequest")
API_PIN = re.compile(r"\b(?:sha|expectedHeadOid)\b['\"]?\s*[=:]?\s*['\"]?[0-9a-f]{40}\b")
SHELLISH = re.compile(r"\b(?:ba|z|da|k)?sh\b|\beval\b|\bsource\b")
INDIRECT = re.compile(r"[$`]")


def strip_heredocs(command: str) -> str:
    def keep(m: re.Match[str]) -> str:
        line = command[command.rfind("\n", 0, m.start()) + 1 : m.end(1)]
        body = f"\n{m.group(4) or ''}" if SHELLISH.search(line) else ""
        return m.group(1) + body + "\n"

    return HEREDOC.sub(keep, command)


def merge_bad(rest: str) -> bool:
    return re.search(r"--admin\b", rest) is not None or PIN.search(rest) is None


def api_bad(text: str) -> bool:
    return API_MERGE.search(text) is not None and API_PIN.search(text) is None


def subcommand(tokens: list[str], start: int, word: str) -> int | None:
    """Index after `word`, skipping gh options (and the values of -R/--repo); None if absent."""
    j = start
    while j < len(tokens) and tokens[j].startswith("-"):
        j += 2 if tokens[j] in ("-R", "--repo") else 1
    return j + 1 if j < len(tokens) and tokens[j] == word else None


def loose_bad(text: str) -> bool:
    m = LOOSE.search(text)
    if m and merge_bad(text[m.end() :]):
        return True
    return LOOSE_API.search(text) is not None and api_bad(text)


def violates(command: str) -> bool:
    text = strip_heredocs(command).replace("\\\n", " ")
    parsed = segments(text)
    if parsed is None:
        return MENTIONS.search(text) is not None
    for tokens in parsed[0]:
        if any(os.path.basename(t) in SHELLS or t == "eval" or INDIRECT.search(t) for t in tokens):
            if loose_bad(" ".join(tokens)):
                return True
        for i, tok in enumerate(tokens):
            if os.path.basename(tok) not in ("gh", "gh.exe"):
                continue
            pr = subcommand(tokens, i + 1, "pr")
            after = subcommand(tokens, pr, "merge") if pr is not None else None
            if after is not None and merge_bad(" ".join(tokens[after:])):
                return True
            if subcommand(tokens, i + 1, "api") is not None and api_bad(" ".join(tokens[i:])):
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
