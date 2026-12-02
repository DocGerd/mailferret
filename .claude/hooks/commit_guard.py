#!/usr/bin/env python3
"""PreToolUse(Bash) guard for commit-creating git commands in this project.

  commit_guard.py pii    block (exit 2) on credentials/personal data in what the commit records
  commit_guard.py tests  block (exit 2) if the affected `tests/unit` fail (all of them when unsure); skipped without pyproject.toml,
                         when only docs and root files change, or for plain replay forms (pull, merge, rebase, ...)
  commit_guard.py all    both, PII first

A command that could create a commit but cannot be parsed unambiguously (shell
expansion, an unknown subcommand or alias, `bash -c`, broken quoting) is
treated as a commit and scanned in full. A commit is checked when its target
shares this project's git common dir (any linked worktree, wherever it lives);
other repositories are left alone. Any error on a possible commit blocks it.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

# CI `pii-check` on every PR is the authoritative gate; this hook is defense in depth.
GIT = ["git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null"]
# The hook timeout in settings.json is 600 s. All steps share this deadline so the hook never times out.
DEADLINE = time.monotonic() + 540
PYTEST_CAP_S = 420
# Inherited, these give the commit another repo, index or config than the guard resolves: a commit then blocks.
REDIRECTING_ENV = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY",
                   "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE", "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT")

PUNCT = ";&|()<>\n"
GIT_OPTS_WITH_VALUE = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--config-env",
                       "--super-prefix", "--list-cmds"}
COMMIT_OPTS_WITH_VALUE = {
    "-m", "--message", "-F", "--file", "-C", "--reuse-message", "-c", "--reedit-message",
    "--author", "--date", "--fixup", "--squash", "-t", "--template", "--cleanup", "--trailer",
    "--pathspec-from-file", "--strategy", "--strategy-option",
}
SHORT_WITH_VALUE = {"commit": set("mFCct"), "merge": set("mFsX"), "commit-tree": set("mFp")}
# Subcommands that create commits from the index, the working tree or external input.
COMMIT_LIKE = {"commit", "merge", "cherry-pick", "revert", "am", "rebase", "stash", "commit-tree", "pull",
               "filter-branch", "citool", "gui"}
# Create commits from new index/worktree content, so the tests run.
NEW_CONTENT = {"commit", "am", "commit-tree", "citool", "gui", "filter-branch"}
# Plain replay forms of these skip the tests (CI covers the result); any other option runs them.
REPLAY = {"pull", "merge", "rebase", "cherry-pick", "revert", "stash"}
REPLAY_OPTS = {"-q", "--quiet", "-v", "--verbose", "--ff", "--ff-only", "--no-edit", "--no-rebase", "--rebase",
               "--autostash", "--no-autostash", "--abort", "--quit", "--skip", "-u", "--include-untracked",
               "-k", "--keep-index"}
# Known not to create commits. Anything else (an alias, a plugin) is ambiguous.
NON_COMMITTING = {
    "log", "show", "diff", "status", "grep", "blame", "shortlog", "rev-list", "rev-parse", "describe",
    "cat-file", "ls-files", "ls-tree", "diff-tree", "diff-index", "diff-files", "show-ref", "for-each-ref",
    "reflog", "branch", "tag", "add", "rm", "mv", "restore", "reset", "checkout", "switch", "fetch", "clone",
    "init", "remote", "clean", "format-patch", "help", "version", "worktree", "whatchanged", "name-rev",
    "merge-base", "push", "config", "gc", "fsck", "prune", "ls-remote", "show-branch", "range-diff",
    "apply", "archive", "bundle", "count-objects", "var", "check-ignore", "check-attr", "check-ref-format",
    "hash-object", "verify-commit", "verify-tag", "maintenance", "sparse-checkout", "lfs", "cherry", "symbolic-ref",
    "merge-tree",
}
# Deliberately absent: `bisect run` and `submodule foreach` execute arbitrary commands.
WRAPPERS = {"timeout", "time", "nice", "nohup", "stdbuf", "command", "builtin", "env", "then", "do", "else",
            "exec", "!", "{", "if", "while", "until", "elif"}
SHELLS = {"bash", "sh", "zsh", "dash", "ksh"}
COULD_COMMIT = re.compile(r"\bgit\b|[$`]|\b(?:" + "|".join(map(re.escape, COMMIT_LIKE)) + r")\b")
MAX_DEPTH = 6
MAX_HEREDOCS = 8
MAX_SUBSTITUTIONS = 256
# Heads that only read stdin as data; any other head (sed, awk, xargs, a shell, an interpreter) may execute it.
DATA_SINKS = {"cat", "tee", "gh", "git", "grep", "egrep", "fgrep", "wc", "head", "tail", "sort", "uniq", "cut", "tr",
              "diff", "base64", "jq", "printf", "echo", "true", "read"}
# A heredoc body is data only when every command of the line is a data sink or one of these.
HARMLESS_HEADS = {"}", "cd", "pushd", "popd", "ls", "mkdir", "rm", "mv", "cp", "touch", "pwd", "sleep", "test", "[", "false", ":"}
BENIGN_GIT_ENV = {"GIT_TERMINAL_PROMPT", "GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_AUTHOR_DATE", "GIT_COMMITTER_NAME",
                  "GIT_COMMITTER_EMAIL", "GIT_COMMITTER_DATE", "GIT_TRACE", "GIT_CURL_VERBOSE", "GIT_OPTIONAL_LOCKS"}
ASSIGNMENT = re.compile(r"(\w+)\+?=(.*)", re.S)
ENV_BUILTINS = {"export", "declare", "typeset", "readonly", "local"}
BENIGN_CONFIG = re.compile(r"color\..+|core\.quotepath|core\.abbrev|advice\..+|user\.name|user\.email")
# Not committing, but only in these forms; every other form of the subcommand is ambiguous.
QUIET_FORMS = {
    "notes": {"show", "list"}, "submodule": {"status", "summary"}, "stash": {"list", "show"},
    "bisect": {"start", "good", "bad", "new", "old", "reset", "log", "visualize", "view"},
}
HD_OP = re.compile(r"(?<!<)<<(?!<)")
HD_HEAD = re.compile(r"<<(-?)[ \t]*(?:(['\"])(\w+)\2|(\w+))")
LITERAL_HEAD = re.compile(r"\"\$\(cat[ \t]+<<[ \t]*(['\"])(\w+)\1[ \t]*\n")
LITERAL_TAIL = re.compile(r"\n[ \t\n]*\)\"")
NOT_CLEAN = re.compile(r"\$['{]")
PLACEHOLDER = re.compile(r"\$\x00(\d+)\x00")
LITERAL_REF = re.compile(r"\$\x00b(\d+)\x00")
LITERAL_PREFIX = re.compile(
    r"(?:^|[;&|(\n])[ \t]*(?:\w+=\S*[ \t]+)*(?:\S*/)?git\b[^;&|\n()`$]*?\scommit\b[^;&|\n()`$]*"
    r"(?:\s-[A-Za-z]*m[ \t]*|\s--message(?:=|[ \t]+))$")
ANSI_ESCAPED_QUOTE = re.compile(r"\$'(?:[^'\\]|\\[^'])*\\'")
OBFUSCATED_HEAD = re.compile(r"(?:^|[;&|(\n])[ \t]*(?:\w+=\S*[ \t]+)*[\w./-]*\$'")


class Blocked(Exception):
    pass


@dataclass
class Commit:
    detected: bool = False
    ambiguous: bool = False
    worktree: bool = False  # -a/--all/pathspecs/--include/--only: unstaged changes get committed
    adds: bool = False  # git add/rm/mv in the same command
    all_worktrees: bool = False  # the target directory cannot be known: scan every worktree
    prefixed: bool = False  # an env assignment precedes a command: it may carry git config or editors
    replay: bool = False
    env_redirect: bool = False  # export/declare of a GIT_* variable that redirects a later commit
    foreign: bool = False  # a redirection or a segment other than cd or a replay: it may set config or env for a replay
    pull: bool = False  # a plain `git pull` skips the tests unless the config makes it rebase interactively
    new_content: bool = False  # the command may commit content that no existing commit holds
    opaque: bool = False  # rm/mv, merge-like commits: the committed paths are not visible beforehand
    dirs: list[Path] = field(default_factory=list)
    maybe_dirs: list[Path] = field(default_factory=list)  # earlier cd targets a subshell may have returned to
    force_paths: list[Path] = field(default_factory=list)  # `git add -f` pathspecs, absolute
    messages: list[str] = field(default_factory=list)
    message_files: list[Path] = field(default_factory=list)

    def merge(self, other: Commit) -> None:
        for name in ("detected", "ambiguous", "worktree", "adds", "all_worktrees", "opaque", "new_content", "prefixed", "pull", "replay", "foreign", "env_redirect"):
            setattr(self, name, getattr(self, name) or getattr(other, name))
        for name in ("dirs", "maybe_dirs", "force_paths", "messages", "message_files"):
            getattr(self, name).extend(getattr(other, name))


def expands(token: str) -> bool:
    return "$" in token or "`" in token


Seg = tuple[list[str], list[tuple[str, str]]]
OPERATORS = re.compile(r"[<>]\(|&>>|&>|<<<|<<-?|>>|>&|<&|<>|>\||[<>]|\|\||&&|;;&|;;|;&|\|&|.", re.S)


def segments(text: str) -> tuple[list[Seg], bool, bool] | None:
    """Per command: its words and its redirections (operator, operand); plus whether a subshell and a redirection occur."""
    lex = shlex.shlex(text, posix=True, punctuation_chars=PUNCT)
    lex.whitespace, lex.whitespace_split, lex.commenters = " \t\r", True, ""
    try:
        tokens = list(lex)
    except ValueError:
        return None
    out: list[Seg] = [([], [])]
    pending: str | None = None
    subshell = redirected = False
    for tok in tokens:
        if tok and all(c in PUNCT for c in tok):
            for match in OPERATORS.finditer(tok):
                op = match.group()
                if op in ("<(", ">("):  # process substitution
                    subshell, pending = True, None
                    out.append(([], []))
                elif "<" in op or ">" in op:
                    pending, redirected = op, True
                else:
                    subshell = subshell or op in ("(", ")")
                    pending = None
                    out.append(([], []))
        elif pending is not None:
            out[-1][1].append((pending, tok))
            pending = None
        else:
            out[-1][0].append(tok)
    return [s for s in out if s[0] or s[1]], subshell, redirected


def _close_tick(text: str, i: int) -> int | None:
    while i < len(text):
        if text[i] == "\\":
            i += 2
        elif text[i] == "`":
            return i
        else:
            i += 1
    return None


def _skip_double(text: str, i: int) -> int | None:
    while i < len(text):
        if text[i] == "\\":
            i += 2
        elif text[i] == '"':
            return i + 1
        elif text.startswith("$(", i) or text[i] == "`":
            end = _close(text, i + 2) if text[i] == "$" else _close_tick(text, i + 1)
            if end is None:
                return None
            i = end + 1
        else:
            i += 1
    return None


def _close(text: str, i: int) -> int | None:
    """Index of the `)` that closes a `$(` whose body starts at i; None when bash could read it differently."""
    start, level = i, 1
    while i < len(text):
        c = text[i]
        if c == "\\":
            i += 2
            continue
        if c == "'":
            i = text.find("'", i + 1) + 1
            if i == 0:
                return None
            continue
        if c in '"`':
            end = _skip_double(text, i + 1) if c == '"' else _close_tick(text, i + 1)
            if end is None:
                return None
            i = end if c == '"' else end + 1
            continue
        if text.startswith("$'", i) or (c == "#" and (i == start or text[i - 1] in " \t\n;&|()")):
            return None
        level += (c == "(") - (c == ")")
        if level == 0:
            return i
        i += 1
    return None


def extract_substitutions(text: str, subs: list[str], heredoc: bool = False) -> str | None:
    """Text with each `$(...)` and backtick span replaced by `$\\0<n>\\0` (n indexes subs); None when unsure.

    Reads the raw text, so bash's quoting rules apply inside a span. A heredoc, a comment, `case`
    or `$'` inside one cannot be delimited with confidence. In a heredoc body quotes are ordinary
    characters and a backslash escapes only `$`, a backtick, a backslash and a newline.
    """
    out: list[str] = []
    i, double = 0, False
    while i < len(text):
        c = text[i]
        if heredoc and c == "\\":
            step = 2 if text[i + 1 : i + 2] and text[i + 1] in "$`\\\n" else 1
            out.append(text[i : i + step])
            i += step
        elif heredoc and c in "'\"":
            out.append(c)
            i += 1
        elif c == "\\":
            out.append(text[i : i + 2])
            i += 2
        elif c == "'" and not double:
            end = text.find("'", i + 1)
            if end < 0:
                return None
            out.append(text[i : end + 1])
            i = end + 1
        elif c == '"':
            double = not double
            out.append(c)
            i += 1
        elif text.startswith("$'", i) and not double and not heredoc:
            end = i + 2
            while end < len(text) and text[end] != "'":
                end += 2 if text[end] == "\\" else 1
            if end >= len(text):
                return None
            out.append(text[i : end + 1])
            i = end + 1
        elif text.startswith("$(", i) or c == "`":
            tick = c == "`"
            end = _close_tick(text, i + 1) if tick else _close(text, i + 2)
            if end is None:
                return None
            inner = text[i + 1 : end] if tick else text[i + 2 : end]
            inner = re.sub(r"\\([`$\\])", r"\1", inner) if tick else inner
            if HD_OP.search(inner) or re.search(r"\bcase\b", inner) or len(subs) >= MAX_SUBSTITUTIONS:
                return None
            subs.append(inner)
            out.append(f"$\0{len(subs) - 1}\0")
            i = end + 1
        else:
            out.append(c)
            i += 1
    return "".join(out)


REFLOG = re.compile(r"@\{[\w.:+-]*\}")
PLAIN_TOKEN = re.compile(r"[A-Za-z0-9_./:@%+=,~-]*")
PLAIN_TEXT = re.compile(r"[A-Za-z0-9_./:@%+=,~ \t\n&;-]*")
SHELL_BODY = re.compile(r"""(-c\s+)(?:'[^'\\]*'|"[^"$`\\]*")""")


def _plain_token(token: str) -> bool:
    """Only characters the shell leaves alone: no quoting, expansion, glob or `~user`."""
    return PLAIN_TOKEN.fullmatch(REFLOG.sub("", token)) is not None and not token.startswith("~")


def _plain_text(command: str) -> bool:
    """The command holds nothing the shell could rewrite beyond separators and a quoted `-c` body."""
    text = SHELL_BODY.sub(r"\1X", REFLOG.sub("", command))
    return PLAIN_TEXT.fullmatch(text) is not None


def _shell_body(tokens: list[str]) -> str | None:
    """The script of `sh -c <script>`; None when another option follows `-c` (the script is then unknown)."""
    if not tokens or tokens[0] not in SHELLS or "-c" not in tokens[1:-1]:
        return None
    body = tokens[tokens.index("-c") + 1]
    return None if body.startswith(("-", "+")) else body


def _strip_wrappers(tokens: list[str], result: Commit) -> list[str]:
    while tokens and (ASSIGNMENT.fullmatch(tokens[0]) or tokens[0] in WRAPPERS):
        assign = ASSIGNMENT.fullmatch(tokens[0])
        result.prefixed = result.prefixed or assign is not None
        if assign and assign.group(1) in REDIRECTING_ENV:
            result.all_worktrees = result.ambiguous = True
        tokens.pop(0)
        while tokens and (tokens[0].startswith("-") or re.fullmatch(r"[\d.]+[smhd]?", tokens[0])):
            tokens.pop(0)
    return tokens


def _commit_args(rest: list[str], target: Path, result: Commit, sub: str) -> None:
    is_commit, short_with_value = sub == "commit", SHORT_WITH_VALUE[sub]
    def message(value: str) -> None:
        result.messages.append(value)

    def message_file(value: str) -> None:
        if value == "-" or expands(value):
            result.messages.append("\0stdin")
        else:
            result.message_files.append(target / os.path.expanduser(value))

    j = 0
    while j < len(rest):
        arg = rest[j]
        nxt = rest[j + 1] if j + 1 < len(rest) else ""
        if arg == "--":
            result.worktree = result.worktree or (is_commit and j + 1 < len(rest))
            break
        if arg.startswith("--"):
            name, eq, value = arg.partition("=")
            if name in ("--message", "--file"):
                (message if name == "--message" else message_file)(value if eq else nxt)
            if name in ("--trailer", "--author"):
                message(value if eq else nxt)
            if is_commit and name in ("--all", "--include", "--only", "--interactive", "--patch"):
                result.worktree = True
            j += 2 if name in COMMIT_OPTS_WITH_VALUE and not eq else 1
            continue
        if arg.startswith("-") and len(arg) > 1:
            k = 1
            while k < len(arg):
                c = arg[k]
                if c in short_with_value:
                    value = arg[k + 1 :]
                    if not value:
                        value, j = nxt, j + 1
                    if c == "m":
                        message(value)
                    elif c == "F":
                        message_file(value)
                    break
                if is_commit and c in "aiop":
                    result.worktree = True
                k += 1
            j += 1
            continue
        if is_commit:
            result.worktree = True  # pathspec
        j += 1


def _git_segment(tokens: list[str], cur: Path, result: Commit, env_risky: bool = False) -> None:
    if any(expands(t) for t in tokens):
        result.ambiguous = True
    i, cdir, extra, risky = 1, Path(), False, env_risky
    while i < len(tokens) and tokens[i].startswith("-"):
        name, eq, value = tokens[i].partition("=")
        extra = extra or name != "-C"
        if name in ("--git-dir", "--work-tree"):
            result.all_worktrees = True
        if name in GIT_OPTS_WITH_VALUE and not eq:
            value = tokens[i + 1] if i + 1 < len(tokens) else ""
            i += 1
        if name == "-c":  # a config value can name a program that even a read-only subcommand runs
            key, _, setting = value.partition("=")
            risky = risky or not (
                BENIGN_CONFIG.fullmatch(key.lower()) or (key.lower() == "core.pager" and setting == "cat"))
        elif name in ("--config-env", "--exec-path", "--git-dir", "--work-tree"):
            risky = True
        if name == "-C":
            if expands(value):
                result.all_worktrees = True
            cdir = cdir / os.path.expanduser(value)
        i += 1
    sub, rest = (tokens[i], tokens[i + 1 :]) if i < len(tokens) else ("", [])
    target = cur / cdir
    if not sub:
        return
    if sub in ("add", "rm", "mv"):
        result.adds = True
        result.opaque = result.opaque or sub != "add"
    if sub == "add":
        opts = rest[: rest.index("--")] if "--" in rest else rest
        if any(t == "--force" or re.fullmatch(r"-[A-Za-z]*f[A-Za-z]*", t) for t in opts):
            specs = [t for t in rest if t != "--" and not t.startswith("-")]
            for spec in specs or ["."]:
                bad = expands(spec) or spec.startswith(":") or any(t.startswith("--pathspec-from-file") for t in rest)
                result.force_paths.append(target if bad else target / spec)
    if sub not in REPLAY or expands(sub):
        result.foreign = True
    if (sub in NON_COMMITTING or (rest and rest[0] in QUIET_FORMS.get(sub, ()))) and not expands(sub):
        if risky:
            result.detected = result.ambiguous = True
            result.dirs.append(target)
        return
    result.detected = True
    result.dirs.append(target)
    if sub not in COMMIT_LIKE or expands(sub):
        result.ambiguous = True
        return
    result.new_content = result.new_content or sub in NEW_CONTENT
    if sub in REPLAY:
        opts = [t for t in rest if t.startswith("-")]
        result.new_content = result.new_content or result.prefixed or extra or any(t not in REPLAY_OPTS for t in opts)
        result.replay = True
        result.pull = result.pull or sub == "pull"
    if sub != "commit":
        result.worktree = result.opaque = True
    if sub in ("commit", "merge", "commit-tree"):
        _commit_args(rest, target, result, sub)
    if sub == "filter-branch":
        for j, arg in enumerate(rest):
            name, eq, value = arg.partition("=")
            if name.startswith("--") and (name.endswith("-filter") or name == "--setup"):
                result.messages.append(value if eq else (rest[j + 1] if j + 1 < len(rest) else ""))


def _lex(text: str, comments: str) -> list[str]:
    lex = shlex.shlex(text, posix=True, punctuation_chars=PUNCT)
    lex.whitespace, lex.whitespace_split, lex.commenters = " \t\r", True, comments
    return list(lex)


def _clean(text: str) -> bool:
    """One line the shell reads as the lexer does: quotes balanced, no comment, `${` or `$'`, parentheses paired."""
    if NOT_CLEAN.search(text) or text.endswith("\\") or HD_OP.search(text):
        return False
    try:
        tokens = _lex(text, "")
        if tokens != _lex(text, "#"):
            return False
    except ValueError:
        return False
    level = 0
    for token in tokens:
        if token and set(token) <= set(PUNCT) and ("(" in token or ")" in token):
            if "((" in token or "))" in token:
                return False
            level += token.count("(") - token.count(")")
    return level == 0


def _earlier_ok(text: str) -> bool:
    """The lines before the operator's own: quotes and parentheses closed, comments allowed."""
    if "$'" in text or text.count("`") % 2:
        return False
    # Only a whole-line comment without quote characters is dropped (it cannot change quote parity);
    # `#` inside a word is no comment to bash, so any other difference between the lexes is unsure.
    kept = "\n".join(
        line for line in text.split("\n") if not (re.match(r"\s*#", line) and not re.search(r"['\"`$\\]", line)))
    try:
        tokens = _lex(kept, "")
        if tokens != _lex(kept, "#"):
            return False
    except ValueError:
        return False
    level = sum(t.count("(") - t.count(")") for t in tokens if t and set(t) <= set(PUNCT))
    return level == 0


def _confident(text: str, start: int, rest: str = "") -> bool:
    """The operator at `start` is a real one: its line and the text before it are read as the lexer reads them."""
    line = text.rfind("\n", 0, start) + 1
    if line and not _earlier_ok(text[:line]):
        return False
    flat = extract_substitutions(text[line:start] + " " + rest, [])
    return flat is not None and _clean(flat)


def _terminator(text: str, i: int, delim: str, dash: bool) -> tuple[int, int] | None:
    """Start and end of the first line bash takes as the heredoc terminator: equal to the delimiter, nothing else."""
    while i <= len(text):
        nl = text.find("\n", i)
        stop = len(text) if nl < 0 else nl
        line = text[i:stop]
        if (line.lstrip("\t") if dash else line) == delim:
            return i, stop
        if nl < 0:
            return None
        i = nl + 1
    return None


def _body_ok(body: str, delim: str, dash: bool, quoted: bool) -> bool:
    """No line could end the body early: bash 5.2 ends one inside `$(...)` at `D)`, and joins `\\`+newline unquoted."""
    for line in body.split("\n") if body else []:
        if (line.lstrip("\t") if dash else line).startswith(delim):
            return False
        if not quoted and (len(line) - len(line.rstrip("\\"))) % 2:
            return False
    return True


def _strip_literal(text: str, head: re.Match[str], bodies: list[tuple[str, bool]]) -> tuple[str, int] | None:
    """`"$(cat <<'D' ... D )"` with a quoted delimiter is a literal text: a commit message, else a placeholder word."""
    if not _confident(text, head.start()):
        return None
    term = _terminator(text, head.end(), head.group(2), False)
    tail = LITERAL_TAIL.match(text, term[1]) if term else None
    if term is None or tail is None:
        return None
    body = text[head.end() : term[0] - 1] if term[0] > head.end() else ""
    if not _body_ok(body, head.group(2), False, True):
        return None
    start = text[: head.start()]
    word = "BODY" if LITERAL_PREFIX.search(start) else f"$\0b{len(bodies)}\0"
    bodies.append((body, True))
    return start + word + text[tail.end() :], len(start) + len(word)


def _strip_one(text: str, op: re.Match[str], pos: int, bodies: list[tuple[str, bool]]) -> tuple[str, int] | None:
    literal = LITERAL_HEAD.search(text, pos)
    if literal and literal.start() <= op.start() < literal.end():
        return _strip_literal(text, literal, bodies)
    head = HD_HEAD.match(text, op.start())
    if head is None or (head.end() < len(text) and text[head.end()] not in " \t\n;&|"):
        return None
    nl = text.find("\n", head.end())
    if nl < 0 or not _confident(text, op.start(), text[head.end() : nl]):
        return None
    delim, dash, quoted = head.group(3) or head.group(4), bool(head.group(1)), head.group(2) is not None
    term = _terminator(text, nl + 1, delim, dash)
    body = "" if term is None or term[0] <= nl + 1 else text[nl + 1 : term[0] - 1]
    if term is None or not _body_ok(body, delim, dash, quoted):
        return None
    sentinel = f"\0h{len(bodies)}\0"
    bodies.append((body, quoted))
    start = f"{text[: op.start()]}<<< {sentinel}{text[head.end() : nl]}\n"
    return start + text[term[1] + 1 :], len(start)


def strip_heredocs(text: str) -> tuple[str, list[tuple[str, bool]]]:
    """Text with each heredoc body cut out and its header turned into a here-string of `\\0h<n>\\0`.

    Bodies are (text, delimiter quoted). Only a heredoc whose terminator and surroundings are certain is
    cut; anything else stays in the text, where it is read as commands.
    """
    bodies: list[tuple[str, bool]] = []
    pos = 0
    while len(bodies) < MAX_HEREDOCS and (op := HD_OP.search(text, pos)):
        done = _strip_one(text, op, pos, bodies)
        if done is None:
            break
        text, pos = done
    return text, bodies


def _fail_closed(result: Commit, cwd: Path) -> None:
    result.detected = result.ambiguous = result.all_worktrees = True
    result.dirs.append(cwd)


EXPANSION = re.compile(r"\$(?:\x00\d+\x00|\w+|[@*#?$!-])")
GLOB = re.compile(r"[*?\[{$`\\~]")
LAUNCHERS = SHELLS | WRAPPERS | {"xargs", "sudo", "doas", "setsid", "ionice", "taskset", "flock", "chroot", "find",
                                 "parallel", "watch", "script", "su", "nsenter", "systemd-run"}
TEXT_TOKEN = re.compile(r"\$\(|\$\{|\$\w+|[^\s'\"`;|&()<>,\[\]{}]+")
# Programs a heredoc-written file cannot reach: they neither run files nor load them implicitly.
INERT_RUN = {"cd", "pushd", "popd", "test", "[", "true", "false", ":", "echo", "printf", "pwd", "ls", "rm", "mkdir",
             "touch"}
RO_GIT = {"status", "diff", "log", "show", "rev-parse", "ls-files", "ls-remote"}
GH_READ = {"pr": {"view", "list", "diff", "checks", "status", "create", "comment", "review"},
           "issue": {"view", "list", "status", "create", "comment"}}
INTERPRETERS = {"python", "python3"}
TARGET = re.compile(r"/?[\w+=,@%-][\w.+=,@%-]*(?:/[\w+=,@%-][\w.+=,@%-]*)*")
LOADER_NAMES = {"makefile", "gnumakefile", "conftest.py", "sitecustomize.py", "usercustomize.py", "setup.py",
                "setup.cfg", "pyproject.toml", "tox.ini", "pytest.ini", "package.json", "justfile", "rakefile",
                "noxfile.py", "tasks.py", "config", "attributes", "exclude", "gemfile", "dockerfile",
                "cargo.toml", "build.rs", "build.gradle", "pom.xml", "cmakelists.txt", "meson.build", "__init__.py",
                "__main__.py", "package-lock.json", "yarn.lock", "composer.json", "go.mod"}
LOADER_SUFFIXES = (".mk", ".pth", ".cmake", ".gradle", ".rake", ".sh.in")


def _head_could_be_git(head: str, rest: list[str]) -> bool:
    """Whether a command word with an expansion in it could name git or launch it (as main: unless plainly neither)."""
    if any(expands(t) or Path(t).name in ("git", "git.exe") for t in rest) or re.search(r"\$[{'(`]|`", head):
        return True
    pieces = EXPANSION.split(head)
    tail = pieces[-1]
    if len(pieces) == 1 or GLOB.search(tail):
        return True
    if "/" not in tail:
        return re.fullmatch(r"[\w.-]*", tail) is not None
    base = tail.rsplit("/", 1)[1]
    return not base or base.startswith("git") or base in LAUNCHERS or Path(base).stem in LAUNCHERS


def _text_could_commit(text: str) -> bool:
    """Text that cannot be read as shell: whether it names a commit-capable git or any commit-creating word."""
    if not re.search(r"\bgit\b", text):
        return False
    if set(re.findall(r"[\w-]+", text)) & COMMIT_LIKE:
        return True
    for match in re.finditer(r"\bgit\b", text):
        words = iter(TEXT_TOKEN.findall(text[match.end() : match.end() + 400]))
        for word in words:
            name, eq, _ = word.partition("=")
            if not word.startswith("-"):
                if word not in NON_COMMITTING:
                    return True
                break
            if name in ("--config-env", "--exec-path", "--git-dir", "--work-tree"):
                return True
            if name == "-c":
                key = (word[2:] if len(word) > 2 else next(words, "")).partition("=")[0]
                if not BENIGN_CONFIG.fullmatch(key.lower()):
                    return True
            elif name in GIT_OPTS_WITH_VALUE and not eq:
                next(words, None)
    return False


def _plain_target(path: str) -> bool:
    """A normalised relative or absolute path of plain components that nothing picks up implicitly."""
    if not TARGET.fullmatch(path) or os.path.normpath(path) != path:
        return False
    parts = path.split("/")
    if path.startswith("/") and parts[1] in ("dev", "proc", "sys"):
        return False
    name = parts[-1].lower()
    return "hooks" not in parts[:-1] and name not in LOADER_NAMES and not name.endswith(LOADER_SUFFIXES)


def _writer_files(raw: list[str], redirects: list[tuple[str, str]]) -> list[str]:
    """Files a plain `cat > f` / `tee [-a] f` writes from a heredoc; empty for any other shape."""
    if not raw or not any(op == "<<<" for op, _ in redirects):
        return []
    others = [(op, operand) for op, operand in redirects if op != "<<<"]
    if raw == ["cat"] and all(op in (">", ">>") for op, _ in others):
        files = [operand for _, operand in others]
    elif raw[0] == "tee" and not others and all(t == "-a" or not t.startswith("-") for t in raw[1:]):
        files = [t for t in raw[1:] if t != "-a"]
    else:
        return []
    return files if files and all(_plain_target(f) for f in files) else []


def _inert_segment(raw: list[str], redirects: list[tuple[str, str]]) -> bool:
    if not raw or raw[0] not in INERT_RUN | {"git", "gh"}:
        return False
    if raw[0] == "git":
        i = 1
        while i < len(raw) and raw[i] in ("-C", "--no-pager", "-P"):
            i += 2 if raw[i] == "-C" else 1
        return (i < len(raw) and raw[i] in RO_GIT and not any(
            t.startswith(("--output", "-O", "--ext-diff", "--open-files")) for t in raw[i + 1 :]))
    if raw[0] == "gh":
        return len(raw) > 1 and (raw[1] == "api" or (len(raw) > 2 and raw[2] in GH_READ.get(raw[1], ())))
    return True


def _interpreter_run(raw: list[str], written: set[str]) -> str | None:
    """F of `python F` or `uv run python F` when F is a file this command wrote: nothing else is loaded from the arguments."""
    words = raw[2:] if raw[:2] == ["uv", "run"] else raw
    return words[1] if len(words) == 2 and words[0] in INTERPRETERS and words[1] in written else None


def _here_string(operand: str, bodies: list[tuple[str, bool]], tokens: list[str], exec_stdin: bool, cur: Path,
                 depth: int, result: Commit, mentions_git: bool, file_script: bool = False) -> None:
    """A heredoc body or here-string: data for a reader, a script for anything that may execute its stdin."""
    sentinel = re.fullmatch(r"\0h(\d+)\0", operand)
    body, quoted = bodies[int(sentinel.group(1))] if sentinel else (operand, False)
    if tokens and Path(tokens[0]).name in DATA_SINKS and not exec_stdin:
        if sentinel and not quoted and mentions_git and ("$(" in body or "`" in body):
            subs: list[str] = []  # an unquoted body expands; its quotes are ordinary text
            if extract_substitutions(body, subs, heredoc=True) is None:
                _fail_closed(result, cur)
                return
            for inner in subs:
                result.merge(analyse(inner, cur, depth + 1, mentions_git))
            result.merge(analyse(body, cur, depth + 1, mentions_git))
        return
    result.merge(analyse(body, cur, depth + 1, mentions_git, file_script))


def analyse(command: str, cwd: Path, depth: int = 0, git_hint: bool = False, script: bool = False) -> Commit:
    try:
        return _analyse(command.replace("\0", ""), cwd, depth, git_hint, script)
    except Exception:  # a crash would block the session; unsure means a possible commit
        result = Commit()
        if COULD_COMMIT.search(command):
            _fail_closed(result, cwd)
            result.messages.append(command)
        return result


def _unsafe_env(prefix: list[str]) -> bool:
    for token in prefix:
        assign = ASSIGNMENT.fullmatch(token)
        if assign and assign.group(1).startswith("GIT_") and assign.group(1) not in BENIGN_GIT_ENV:
            if not (assign.group(1) == "GIT_PAGER" and assign.group(2) in ("cat", "")):
                return True
    return False


def _analyse(command: str, cwd: Path, depth: int, git_hint: bool, script: bool = False) -> Commit:
    result = Commit()
    if depth > MAX_DEPTH:
        _fail_closed(result, cwd)
        return result
    text, bodies = strip_heredocs(command)
    comments = [  # whole-line comments bash and the lexer certainly read alike
        line.split() for line in text.split("\n") if line.lstrip().startswith("#") and not re.search(r"['\"`$\\]", line)]
    text = text.replace("\\\n", " ")  # line continuations
    mentions_git = git_hint or re.search(r"\bgit\b", command) is not None
    if OBFUSCATED_HEAD.search(command) or (mentions_git and ANSI_ESCAPED_QUOTE.search(command)):
        _fail_closed(result, cwd)
        result.messages.append(command)
    subs: list[str] = []
    extracted = extract_substitutions(text, subs)
    parsed = segments(extracted) if extracted is not None else None

    def restore(value: str, literals: bool = True) -> str:
        for _ in range(3):
            value = PLACEHOLDER.sub(lambda m: f"$({subs[int(m.group(1))]})", value)
            if literals:
                value = LITERAL_REF.sub(lambda m: bodies[int(m.group(1))][0], value)
        return value

    if parsed is None:
        if mentions_git and not (script and not _text_could_commit(command)):
            _fail_closed(result, cwd)
            result.messages.append(command)
    else:
        segs, subshell, redirected = parsed
        result.foreign = result.foreign or redirected
        cur, visited = cwd, [cwd]
        unplain = False
        def comment(raw: list[str]) -> bool:
            return bool(raw) and raw[0].startswith("#") and any(words[: len(raw)] == raw for words in comments)

        heads = [[] if comment(raw) else _strip_wrappers(list(raw), Commit()) for raw, _ in segs]
        exec_stdin = any(
            h and not (len(h) == 1 and i + 1 < len(segs) and segs[i + 1][0][:1] == ["{"])  # `f() {`
            and (expands(h[0]) or Path(h[0]).name not in DATA_SINKS | HARMLESS_HEADS)
            for i, h in enumerate(heads))
        line_runs = exec_stdin or redirected or "|" in extracted
        writers = {i: _writer_files(raw, redirects) for i, (raw, redirects) in enumerate(segs)}
        written = {f for files in writers.values() for f in files}
        run_files = {f for raw, _ in segs if (f := _interpreter_run(raw, written))}
        interpreter = bool(run_files)
        quiet_files = (
            exec_stdin and not subshell and not subs and "|" not in extracted and not re.search(r"[<>]\(", extracted)
            and all(writers[i] or comment(raw) or _interpreter_run(raw, written) is not None
                    or (_inert_segment(raw, redirects) and not (interpreter and redirects))
                    for i, (raw, redirects) in enumerate(segs)))
        for seg_index, (raw, redirects) in enumerate(segs):
            for tok in [*raw, *(target for _, target in redirects)]:
                for index in PLACEHOLDER.findall(tok):
                    result.merge(analyse(subs[int(index)], cur, depth + 1, mentions_git))
            tokens = _strip_wrappers(list(raw), result)
            if not tokens or Path(tokens[0]).name not in DATA_SINKS or line_runs:
                for tok in raw:  # a literal heredoc text that is no message is a word of this command
                    for index in LITERAL_REF.findall(tok):
                        result.merge(analyse(bodies[int(index)][0], cur, depth + 1, mentions_git))
            for op, target in redirects:
                if op == "<<<":
                    sentinel = re.fullmatch(r"\0h(\d+)\0", target)
                    data = bool(sentinel) and quiet_files and bool(writers[seg_index])
                    judged = data and all(f in run_files for f in writers[seg_index])
                    _here_string(restore(target), bodies, tokens, exec_stdin and (interpreter or not data), cur, depth,
                                 result, mentions_git, judged)
            checked = list(raw)
            body = _shell_body(tokens)
            if body is not None:
                checked.remove(body)  # analysed on its own, but it must itself be plain text
                unplain = unplain or not _plain_text(body)
            unplain = unplain or not all(_plain_token(t) for t in checked)
            if not tokens:
                continue
            head = tokens[0]
            if head in ENV_BUILTINS and any(
                (m := ASSIGNMENT.fullmatch(t)) and m.group(1) in REDIRECTING_ENV for t in tokens[1:]
            ):
                result.env_redirect = True
            if head in ("cd", "pushd", "popd"):
                args = [t for t in tokens[1:] if not t.startswith("-")]
                if head == "popd" or (args and (args[0] == "-" or expands(args[0]))):
                    result.all_worktrees = True
                else:
                    cur = cur / os.path.expanduser(args[0]) if args else Path.home()
                    visited.append(cur)
                continue
            if body is not None:
                result.merge(analyse(restore(body), cur, depth + 1, mentions_git))
                continue
            if expands(head) or Path(head).name not in ("git", "git.exe"):
                result.foreign = True
                seg = restore(" ".join(tokens), literals=Path(head).name not in DATA_SINKS)
                words = set(re.findall(r"[\w-]+", seg))
                if (expands(head) and mentions_git and _head_could_be_git(head, tokens[1:])) or (re.search(r"\bgit\b", seg) and words & COMMIT_LIKE):
                    # xargs/sudo/env -C git commit, $G commit: directory and message are unknown.
                    result.detected = result.ambiguous = result.all_worktrees = True
                    result.dirs.append(cur)
                    result.messages.append(seg)
                continue
            _git_segment(tokens, cur, result, _unsafe_env(raw[: len(raw) - len(tokens)]))
        if subshell and len(visited) > 1:
            result.maybe_dirs.extend(visited)
        if result.replay and unplain:
            result.foreign = True
    if result.detected:
        result.messages.extend(text for text, _ in bodies)
        if "\0stdin" in result.messages:
            result.messages = [m for m in result.messages if m != "\0stdin"]
            if not bodies:
                result.messages.append(command)  # piped message: the command text is all we can see
    if result.env_redirect and result.detected:
        result.all_worktrees = result.ambiguous = True
    if result.ambiguous:
        result.worktree = result.adds = True
    if result.replay and not _plain_text(command):
        result.foreign = True
    if result.replay and result.prefixed:
        result.foreign = True
    if result.replay and result.foreign:
        result.new_content = True
    result.messages = [restore(text) for text in result.messages]
    return result


def remaining(cap: float) -> float:
    left = DEADLINE - time.monotonic()
    if left < 5:
        raise Blocked("Commit blocked: the guard ran out of its time budget.")
    return min(cap, left)


def env_without_git() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def git_out(cwd: Path, *args: str) -> str | None:
    try:
        out = subprocess.run([*GIT, *args], cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                             timeout=remaining(15))
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() if out.returncode == 0 else None


def repo_of(path: Path) -> tuple[Path, Path] | None:
    """(toplevel, common git dir) of the work tree containing path."""
    out = git_out(path, "rev-parse", "--path-format=absolute", "--show-toplevel", "--git-common-dir")
    lines = (out or "").splitlines()
    if len(lines) != 2:
        return None
    return Path(lines[0]).resolve(), Path(lines[1]).resolve()


def worktrees(project: Path) -> list[Path]:
    out = git_out(project, "worktree", "list", "--porcelain")
    if out is None:
        raise Blocked("Commit blocked: cannot list this repository's worktrees.")
    paths = [Path(line[9:]) for line in out.splitlines() if line.startswith("worktree ")]
    return [p for p in paths if p.is_dir()]  # stale (prunable) entries have no directory


def run_scanner(project: Path, cwd: Path, args: list[str]) -> None:
    scanner = project / "scripts" / "pii_check.py"
    if not scanner.is_file():
        raise Blocked("Commit blocked: scripts/pii_check.py is missing.")
    try:
        res = subprocess.run([sys.executable, str(scanner), *args], cwd=cwd, stdin=subprocess.DEVNULL,
                             capture_output=True, text=True, errors="replace", timeout=remaining(120))
    except (OSError, subprocess.SubprocessError) as exc:
        raise Blocked(f"Commit blocked: PII scanner did not run ({exc.__class__.__name__}).") from None
    if res.returncode != 0:
        raise Blocked(f"Commit blocked by the PII guard (scanner exit {res.returncode}).\n{res.stderr.strip()}")


def run_pii(project: Path, root: Path, commit: Commit) -> None:
    args = ["--staged"]
    args += ["--unstaged"] if commit.worktree or commit.adds else []
    args += ["--include-untracked"] if commit.adds else []
    for path in commit.force_paths:
        resolved = path.resolve()
        if resolved == root or root in resolved.parents:
            args += ["--force-added", str(resolved)]
    run_scanner(project, root, args)


def run_messages(project: Path, root: Path, commit: Commit) -> None:
    if not (commit.messages or commit.message_files):
        return
    with tempfile.TemporaryDirectory() as tmp:
        text_file = Path(tmp) / "message"
        text_file.write_text("\n".join(commit.messages), encoding="utf-8")
        args = ["--message-file", str(text_file)]
        for path in commit.message_files:
            args += ["--message-file", str(path)]
        run_scanner(project, root, args)


FULL = ["tests/unit"]


def targets(paths: list[str], unit: Path) -> list[str] | None:
    """The pytest paths the changed `paths` need; None when only docs and root files change. Unsure: all unit tests."""
    if not paths:
        return FULL
    packages: set[str] = set()
    for path in paths:
        parts = path.split("/")
        if (parts[0] == "docs" and path != "docs/ARCHITECTURE.md") or (
            len(parts) == 1 and path.endswith(".md") and path != "README.md"
        ):
            continue
        owned = len(parts) > 3 and (
            parts[:2] == ["src", "mailferret"]
            or (parts[:2] == ["tests", "unit"] and re.fullmatch(r"test_.*\.py", parts[-1]))
        )
        if not owned or not (unit / parts[2]).is_dir():
            return FULL
        packages.add(parts[2])
    return [f"tests/unit/{name}" for name in sorted(packages)] or None


def changed_paths(root: Path, commit: Commit) -> list[str]:
    """Staged paths, plus unstaged and untracked ones when the command also commits those. Empty when unknown."""
    if commit.ambiguous or commit.all_worktrees or commit.opaque or commit.force_paths:
        return []
    queries = [["diff", "--cached"]]
    if commit.worktree or commit.adds:
        queries += [["diff"], ["ls-files", "--others", "--exclude-standard"]]
    paths: list[str] = []
    for query in queries:
        try:
            res = subprocess.run([*GIT, *query, "--name-only", "--no-renames", "-z"], cwd=root,
                                 stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=remaining(15))
        except (OSError, subprocess.SubprocessError):
            return []
        if res.returncode != 0:
            return []
        paths += [p for p in res.stdout.split("\0") if p]
    return paths


def pull_is_plain(root: Path) -> bool:
    """True when no pull/branch rebase setting is anything but true/false; a failed read is not plain."""
    try:
        res = subprocess.run([*GIT, "config", "--get-regexp", r"^(pull|branch\..*)\.rebase$"], cwd=root,
                             stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=remaining(15))
    except (OSError, subprocess.SubprocessError):
        return False
    if res.returncode == 1:  # no match
        return True
    values = [line.partition(" ")[2].strip().lower() for line in res.stdout.splitlines()]
    return res.returncode == 0 and all(v in ("true", "false") for v in values)


def run_tests(root: Path, commit: Commit) -> None:
    if not (root / "pyproject.toml").is_file():
        return
    if not (commit.new_content or commit.ambiguous or (commit.pull and not pull_is_plain(root))):
        return
    paths = targets(changed_paths(root, commit), root / "tests" / "unit")
    if paths is None:
        return
    command = ["uv", "run", "pytest", "-q", "-x", "-n", "auto", "--maxprocesses=4", *paths]
    try:
        res = subprocess.run(command, cwd=root, stdin=subprocess.DEVNULL,
                             capture_output=True, text=True, errors="replace", env=env_without_git(),
                             timeout=remaining(PYTEST_CAP_S))
    except FileNotFoundError:
        raise Blocked("Commit blocked: uv not found, tests cannot run.") from None
    except subprocess.TimeoutExpired:
        raise Blocked("Commit blocked: the test suite timed out.") from None
    if res.returncode != 0:  # 5 (nothing collected) blocks too: the path is explicit
        tail = "\n".join((res.stdout + res.stderr).strip().splitlines()[-30:])
        raise Blocked(f"Commit blocked: `{' '.join(command)}` failed (exit {res.returncode}).\n{tail}")


def main(mode: str, payload: dict) -> int:
    cwd = Path(payload.get("cwd") or os.getcwd())
    commit = analyse(str((payload.get("tool_input") or {}).get("command") or ""), cwd)
    if not commit.detected:
        return 0
    project = Path(os.environ.get("CLAUDE_PROJECT_DIR") or "").resolve()
    if not (project / ".git").exists():
        return 0
    try:
        inherited = sorted(k for k in REDIRECTING_ENV if k in os.environ)
        if inherited:
            raise Blocked(f"Commit blocked: inherited {', '.join(inherited)} would redirect the commit; "
                          "unset it in the environment that starts Claude Code.")
        own = repo_of(project)
        if own is None:
            raise Blocked("Commit blocked: cannot resolve this project's git repository.")
        targets = list(dict.fromkeys(commit.dirs or [cwd]))
        if commit.all_worktrees:
            targets += worktrees(project)
        roots: dict[Path, None] = {}
        for target in targets + [d for d in dict.fromkeys(commit.maybe_dirs) if d not in targets]:
            repo = repo_of(target)
            if repo is None and target not in targets:
                continue
            if repo is None:
                raise Blocked("Commit blocked: a commit target is not a resolvable git work tree "
                              f"({target}). Run the commit from inside the repository.")
            if repo[1] == own[1]:
                roots[repo[0]] = None
        if not roots:
            return 0
        steps = {"pii": ("pii",), "tests": ("tests",)}.get(mode, ("pii", "tests"))
        if "pii" in steps:
            run_messages(project, next(iter(roots)), commit)
        for root in roots:
            for step in steps:
                run_pii(project, root, commit) if step == "pii" else run_tests(root, commit)
    except Blocked as exc:
        print(str(exc), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raw = sys.stdin.read()
    try:
        data = json.loads(raw)
        command = str(((data.get("tool_input") or {}) if isinstance(data, dict) else {}).get("command") or "")
    except (ValueError, AttributeError):
        sys.exit(2 if COULD_COMMIT.search(raw) else 0)
    try:
        sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "all", data))
    except Exception as exc:
        # A crash must not let a possible commit through; anything else passes.
        print(f"commit_guard: internal error {exc.__class__.__name__}", file=sys.stderr)
        sys.exit(2 if COULD_COMMIT.search(command) else 0)
