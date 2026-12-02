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
SHORT_WITH_VALUE = {"commit": set("mFCct"), "merge": set("mFsX")}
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
    "hash-object", "verify-commit", "verify-tag", "maintenance", "sparse-checkout", "lfs",
}
# Deliberately absent: `bisect run` and `submodule foreach` execute arbitrary commands.
WRAPPERS = {"timeout", "time", "nice", "nohup", "stdbuf", "command", "builtin", "env", "then", "do", "else",
            "exec", "!", "{", "if", "while", "until", "elif"}
SHELLS = {"bash", "sh", "zsh", "dash", "ksh"}
COULD_COMMIT = re.compile(r"\bgit\b|[$`]|\b(?:" + "|".join(map(re.escape, COMMIT_LIKE)) + r")\b")
HEREDOC = re.compile(r"(<<-?[ \t]*(['\"]?)([A-Za-z_]\w*)\2[^\n]*)\n(?:(.*?)\n)?[ \t]*\3[ \t]*(?=\n|$)", re.S)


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
        for name in ("detected", "ambiguous", "worktree", "adds", "all_worktrees", "opaque", "new_content", "prefixed", "pull", "replay", "foreign"):
            setattr(self, name, getattr(self, name) or getattr(other, name))
        for name in ("dirs", "maybe_dirs", "force_paths", "messages", "message_files"):
            getattr(self, name).extend(getattr(other, name))


def expands(token: str) -> bool:
    return "$" in token or "`" in token


def segments(text: str) -> tuple[list[list[str]], bool, bool] | None:
    """Command words split at shell operators, redirections dropped; plus whether a subshell and a redirection occur."""
    lex = shlex.shlex(text, posix=True, punctuation_chars=PUNCT)
    lex.whitespace, lex.whitespace_split, lex.commenters = " \t\r", True, ""
    try:
        tokens = list(lex)
    except ValueError:
        return None
    out: list[list[str]] = [[]]
    skip = subshell = redirected = False
    for tok in tokens:
        if skip:
            skip = False
        elif tok and all(c in PUNCT for c in tok):
            if ("<" in tok or ">" in tok) and "(" not in tok:  # `<(`/`>(` open a process substitution
                skip = redirected = True  # redirection target
            else:
                subshell = subshell or "(" in tok or ")" in tok
                out.append([])
        else:
            out[-1].append(tok)
    return [s for s in out if s], subshell, redirected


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
    while tokens and (re.fullmatch(r"\w+=.*", tokens[0]) or tokens[0] in WRAPPERS):
        result.prefixed = result.prefixed or re.fullmatch(r"\w+=.*", tokens[0]) is not None
        if tokens[0].startswith(("GIT_DIR=", "GIT_WORK_TREE=", "GIT_INDEX_FILE=", "GIT_COMMON_DIR=")):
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


def _git_segment(tokens: list[str], cur: Path, result: Commit) -> None:
    if any(expands(t) for t in tokens):
        result.ambiguous = True
    i, cdir, extra = 1, Path(), False
    while i < len(tokens) and tokens[i].startswith("-"):
        name, eq, value = tokens[i].partition("=")
        extra = extra or name != "-C"
        if name in ("--git-dir", "--work-tree"):
            result.all_worktrees = True
        if name in GIT_OPTS_WITH_VALUE and not eq:
            value = tokens[i + 1] if i + 1 < len(tokens) else ""
            i += 1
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
    if sub in NON_COMMITTING and not expands(sub):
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
    if sub in ("commit", "merge"):
        _commit_args(rest, target, result, sub)


def analyse(command: str, cwd: Path) -> Commit:
    result = Commit()
    bodies: list[str] = []

    def keep_header(m: re.Match[str]) -> str:
        bodies.append(m.group(4) or "")
        return m.group(1)

    text = HEREDOC.sub(keep_header, command).replace("\\\n", " ")  # line continuations
    parsed = segments(text)
    mentions_git = re.search(r"\bgit\b", command) is not None
    if parsed is None:
        if mentions_git:
            result.detected = result.ambiguous = result.all_worktrees = True
            result.dirs.append(cwd)
    else:
        segs, subshell, redirected = parsed
        result.foreign = result.foreign or redirected
        cur, visited = cwd, [cwd]
        unplain = False
        for raw in segs:
            tokens = _strip_wrappers(list(raw), result)
            checked = list(raw)
            body = _shell_body(tokens)
            if body is not None:
                checked.remove(body)  # analysed on its own, but it must itself be plain text
                unplain = unplain or not _plain_text(body)
            unplain = unplain or not all(_plain_token(t) for t in checked)
            if not tokens:
                continue
            head = tokens[0]
            if head in ("cd", "pushd", "popd"):
                args = [t for t in tokens[1:] if not t.startswith("-")]
                if head == "popd" or (args and (args[0] == "-" or expands(args[0]))):
                    result.all_worktrees = True
                else:
                    cur = cur / os.path.expanduser(args[0]) if args else Path.home()
                    visited.append(cur)
                continue
            if body is not None:
                result.merge(analyse(body, cur))
                continue
            if expands(head) or Path(head).name not in ("git", "git.exe"):
                result.foreign = True
                seg = " ".join(tokens)
                words = set(re.findall(r"[\w-]+", seg))
                if (expands(head) and mentions_git) or (re.search(r"\bgit\b", seg) and words & COMMIT_LIKE):
                    # xargs/sudo/env -C git commit, $G commit: directory and message are unknown.
                    result.detected = result.ambiguous = result.all_worktrees = True
                    result.dirs.append(cur)
                    result.messages.append(seg)
                continue
            _git_segment(tokens, cur, result)
        if subshell and len(visited) > 1:
            result.maybe_dirs.extend(visited)
        if result.replay and unplain:
            result.foreign = True
    if result.detected:
        result.messages.extend(bodies)
        if "\0stdin" in result.messages:
            result.messages = [m for m in result.messages if m != "\0stdin"]
            if not bodies:
                result.messages.append(command)  # piped message: the command text is all we can see
    if result.ambiguous:
        result.worktree = result.adds = True
    if result.replay and not _plain_text(command):
        result.foreign = True
    if result.replay and result.prefixed:
        result.foreign = True
    if result.replay and result.foreign:
        result.new_content = True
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
