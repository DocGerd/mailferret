"""``subproc`` is a leaf: it imports nothing else from mailferret."""

from __future__ import annotations

import ast
from pathlib import Path

import mailferret.subproc as subproc

ROOT = Path(subproc.__file__).parent


def _imports(path: Path) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert not node.level, f"relative import in {path.name}"
            found.add(node.module or "")
    return found


def test_imports_only_stdlib_and_itself() -> None:
    for path in sorted(ROOT.glob("*.py")):
        for name in _imports(path):
            top = name.split(".")[0]
            assert top != "mailferret" or name.startswith("mailferret.subproc"), (path.name, name)
