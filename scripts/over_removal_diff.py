#!/usr/bin/env python3
"""Over-removal diff for hidden-content changes (CLAUDE.md): text visible at base, gone at HEAD.

    uv run python scripts/over_removal_diff.py <base-ref>

Each side renders the corpus (tests/fixtures/eml plus tests/fixtures/ordinary_snippets) through the
production body path (walk_message, select_body, render_part, extract_text) in its own interpreter,
so the two versions never share an import. HEAD is the current working tree. Prints nothing when
no text went missing.
"""

from __future__ import annotations

import difflib
import json
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
EMIT_TIMEOUT = 900
SPAN_CHARS = 200

Entry = list[str]  # ["ok", text] | ["none"] | ["error", exception name]


def _emit(src: Path, fixtures: Path) -> dict[str, Entry]:
    sys.path.insert(0, str(src))
    import mailferret
    from mailferret.content.extractors import extract_text
    from mailferret.content.mime import PartInfo, part_bytes, select_body, walk_message
    from mailferret.limits import Limits
    from mailferret.query.message_text import Notes, render_part

    if Path(mailferret.__file__ or "").resolve().parents[1] != src.resolve():
        raise RuntimeError(f"mailferret imported from outside {src}")

    limits = Limits()
    out: dict[str, Entry] = {}

    def render(part: PartInfo, data: bytes) -> Entry:
        rendered = render_part(
            part, data, partial=False, max_chars=limits.max_body_chars, limits=limits, notes=Notes()
        )
        return ["none"] if rendered.text is None else ["ok", rendered.text]

    def body_entry(part: PartInfo, raw: bytes) -> Entry:
        return render(part, part_bytes(raw, part, limits))

    def attachment_entry(part: PartInfo, raw: bytes) -> Entry:
        text = extract_text(part, part_bytes(raw, part, limits), limits).text
        return ["none"] if text is None else ["ok", text]

    def snippet_entry(part: PartInfo, path: Path) -> Entry:
        return render(part, path.read_bytes())

    def guarded(key: str, make: Callable[[PartInfo, Any], Entry], part: PartInfo, arg: Any) -> None:
        try:
            out[key] = make(part, arg)
        except Exception as exc:
            out[key] = ["error", type(exc).__name__]

    for path in sorted((fixtures / "eml").glob("*.eml")):
        raw = path.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
        name = path.name
        try:
            tree = walk_message(raw, limits)
            selection = select_body(tree, limits)
            body = [p for p in (selection.part, *selection.extra) if p is not None]
            rest = [
                p
                for p in tree.parts
                if p.is_attachment and p.content_type in ("text/plain", "text/html")
            ]
        except Exception as exc:
            out[name] = ["error", type(exc).__name__]
            continue
        for part in body:
            guarded(f"{name}#{part.section}", body_entry, part, raw)
        for part in rest:
            guarded(f"{name}#{part.section}", attachment_entry, part, raw)

    kinds = {".html": "text/html", ".txt": "text/plain"}
    for path in sorted((fixtures / "ordinary_snippets").iterdir()):
        if path.suffix not in kinds:
            continue
        part = PartInfo("1", kinds[path.suffix], "8bit", None, 1, "utf-8")
        guarded(f"snippet/{path.name}", snippet_entry, part, path)
    return out


def _show(span: str) -> str:
    text = "".join(c if c.isprintable() else f"\\u{ord(c):04x}" for c in span)
    return json.dumps(
        text[:SPAN_CHARS] + ("..." if len(text) > SPAN_CHARS else ""), ensure_ascii=False
    )


def _entry(entry: Entry) -> str:
    return f"ok {_show(entry[1])}" if entry[0] == "ok" else " ".join(entry)


def missing_spans(base: str, head: str) -> list[str]:
    """Runs of whitespace-separated words present in ``base`` and absent from ``head``."""
    a, b = base.split(), head.split()
    spans = []
    for tag, i1, i2, _, _ in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag in ("delete", "replace"):
            spans.append(" ".join(a[i1:i2]))
    return spans


def diff(base: dict[str, Entry], head: dict[str, Entry]) -> list[str]:
    """Report lines; an input that fails or is unrenderable at one side only is itself a finding."""
    lines: list[str] = []
    for key in sorted(base.keys() | head.keys()):
        old, new = base.get(key), head.get(key)
        if old == new:
            continue
        if old is None or new is None:
            lines.append(f"{key}: only at {'base' if new is None else 'HEAD'}")
        elif old[0] != "ok" or new[0] != "ok":
            if old[0] != new[0] or old[0] == "error":
                lines.append(f"{key}: base {_entry(old)}; HEAD {_entry(new)}")
        else:
            spans = missing_spans(old[1], new[1])
            if spans:
                lines.append(f"{key}:")
                lines.extend(f"  - {_show(s)}" for s in spans)
    return lines


def _emit_side(src: Path, fixtures: Path) -> dict[str, Entry]:
    done = subprocess.run(
        [sys.executable, "-I", str(Path(__file__).resolve()), "--emit", str(src), str(fixtures)],
        capture_output=True,
        text=True,
        timeout=EMIT_TIMEOUT,
        check=False,
    )
    if done.returncode != 0:
        raise RuntimeError(f"rendering with {src} failed:\n{done.stderr.strip()}")
    data: dict[str, Entry] = json.loads(done.stdout)
    return data


def run_diff(base_src: Path, head_src: Path, fixtures: Path) -> list[str]:
    return diff(_emit_side(base_src, fixtures), _emit_side(head_src, fixtures))


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed:\n{done.stderr.strip()}")
    return done.stdout.strip()


def main(argv: list[str], repo: Path = REPO) -> int:
    if len(argv) == 3 and argv[0] == "--emit":
        json.dump(_emit(Path(argv[1]), Path(argv[2])), sys.stdout)
        return 0
    if len(argv) != 1 or argv[0].startswith("-"):
        print("usage: over_removal_diff.py <base-ref>", file=sys.stderr)
        return 2
    scratch = Path(tempfile.mkdtemp(prefix="over-removal-"))
    tree = scratch / "base"
    added = False
    try:
        try:
            commit = _git(repo, "rev-parse", "--verify", "--quiet", f"{argv[0]}^{{commit}}")
        except RuntimeError:
            raise RuntimeError(f"not a commit: {argv[0]}") from None
        _git(repo, "worktree", "add", "--detach", str(tree), commit)
        added = True
        lines = run_diff(tree / "src", repo / "src", repo / "tests" / "fixtures")
    except (RuntimeError, OSError, subprocess.SubprocessError, ValueError) as exc:
        print(f"over_removal_diff: {exc}", file=sys.stderr)
        return 1
    finally:
        removed = True
        if added:
            try:
                _git(repo, "worktree", "remove", "--force", str(tree))
            except RuntimeError as exc:
                removed = False
                print(f"over_removal_diff: leftover worktree {tree}: {exc}", file=sys.stderr)
        if removed:
            shutil.rmtree(scratch, ignore_errors=True)
    if lines:
        print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
