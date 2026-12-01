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


SHELLISH = re.compile(r"\b(?:ba|z|da|k)?sh\b|\beval\b|\bsource\b")
SHA40 = re.compile(r"[0-9a-f]{40}")
PR_MERGE = re.compile(r"\bpr\b.*\bmerge\b", re.S)
API_MERGE = re.compile(r"pulls/[^/\s]+/merge")
API_FIELD = re.compile(r"(?:-[fF]|--field|--raw-field)")
SHA_FIELD = re.compile(r"(?:sha|expectedHeadOid)=(.*)", re.S)
INLINE_OID = re.compile(r"expectedHeadOid\s*:\s*([^,)}\s]*)")
REPO_OPTS = ("-R", "--repo")
VALUE_FLAGS = {"-b", "--body", "-t", "--subject", "-F", "--body-file", *REPO_OPTS}
BENIGN_HEADS = {"which", "type", "command", "whereis", "hash", "echo", "ls", "printf", "cat"}


def expands(token: str) -> bool:
    return "$" in token or "`" in token


def strip_heredocs(command: str) -> str:
    def keep(m: re.Match[str]) -> str:
        line = command[command.rfind("\n", 0, m.start()) + 1 : m.end(1)]
        body = f"\n{m.group(4) or ''}" if SHELLISH.search(line) else ""
        return m.group(1) + body + "\n"

    return HEREDOC.sub(keep, command)


def next_word(tokens: list[str], start: int) -> int | None:
    """Index of the first non-option token from `start`, skipping -R/--repo values."""
    j = start
    while j < len(tokens) and tokens[j].startswith("-"):
        j += 2 if tokens[j] in REPO_OPTS else 1
    return j if j < len(tokens) else None


def merge_bad(tokens: list[str]) -> bool:
    if any(t == "--admin" or t.startswith("--admin=") for t in tokens):
        return True
    pins: list[str] = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok == "--match-head-commit":
            pins.append(tokens[i + 1] if i + 1 < len(tokens) else "")
            i += 2
        elif tok.startswith("--match-head-commit="):
            pins.append(tok.partition("=")[2])
            i += 1
        else:
            i += 2 if tok in VALUE_FLAGS else 1
    return len(pins) != 1 or SHA40.fullmatch(pins[0]) is None


def api_bad(tokens: list[str]) -> bool:
    if not any(API_MERGE.search(t) or "mergePullRequest" in t for t in tokens):
        return False
    values: list[str] = []
    for i, tok in enumerate(tokens):
        if i and API_FIELD.fullmatch(tokens[i - 1]):
            field = tok
        elif re.match(r"-[fF]\w+=", tok):
            field = tok[2:]
        else:
            field = ""
        m = SHA_FIELD.fullmatch(field)
        if m:
            values.append(m.group(1))
        for oid in INLINE_OID.findall(tok):
            values.append(oid.strip("\\\"'"))
    return not values or any(SHA40.fullmatch(v) is None for v in values)


def segment_bad(tokens: list[str]) -> bool:
    joined = " ".join(tokens)
    if any(expands(t) for t in tokens) and (
        PR_MERGE.search(joined) or ("api" in tokens and re.search(r"merge", joined))
    ):
        return True
    for i, tok in enumerate(tokens):
        base = os.path.basename(tok)
        if base in SHELLS or base == "eval":
            rest = tokens[i + 1 :]
            if base == "eval":
                rest = [" ".join(rest)]
            if any(violates(t) for t in rest if not t.startswith("-")):
                return True
        if base not in ("gh", "gh.exe"):
            continue
        sub = next_word(tokens, i + 1)
        if sub is None:
            if os.path.basename(tokens[0]) not in BENIGN_HEADS:
                return True
            continue
        if tokens[sub] == "api" and api_bad(tokens[sub + 1 :]):
            return True
        if tokens[sub] == "pr":
            word = next_word(tokens, sub + 1)
            if word is not None and tokens[word] == "merge" and merge_bad(tokens):
                return True
    return False


def violates(command: str) -> bool:
    text = strip_heredocs(command).replace("\\\n", " ")
    parsed = segments(text)
    if parsed is None:
        return MENTIONS.search(text) is not None
    if MENTIONS.search(text) and any(expands(t) for seg in parsed[0] for t in seg):
        return True
    return any(segment_bad(seg) for seg in parsed[0])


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
