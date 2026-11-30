#!/usr/bin/env python3
"""Audit the exact set of a constraints file with `uv audit` (T-13, DF16). Stdlib only.

`uv audit` takes a project or a PEP 723 script, not a constraints file, so the pins become the
`dependencies` of a throwaway script. Every pin is exact, so the script resolves to the file's set.
Exit: 0 clean, 1 a finding, 2 cannot audit.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PIN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*(\[[^\]]*\])?==[^\s;=<>!~]+( *;.+)?")


class CannotAudit(Exception):
    pass


def pins(text: str) -> list[str]:
    found = []
    for line in text.splitlines():
        if not line.strip() or line[0] in "# \t":
            continue
        if not PIN.fullmatch(line.strip()):
            raise CannotAudit(f"not an exact pin: {line.strip()!r}")
        found.append(line.strip())
    if not found:
        raise CannotAudit("no pins")
    return found


def script(requires_python: str, deps: list[str]) -> str:
    lines = [
        "# /// script",
        f"# requires-python = {json.dumps(requires_python)}",
        "# dependencies = [",
    ]
    lines += [f"#   {json.dumps(d)}," for d in deps]
    return "\n".join([*lines, "# ]", "# ///", ""])


def audit(constraints: Path, requires_python: str) -> int:
    uv = shutil.which("uv")
    if uv is None:
        raise CannotAudit("uv not found on PATH")
    try:
        deps = pins(constraints.read_text(encoding="utf-8"))
    except OSError as exc:
        raise CannotAudit(str(exc)) from exc
    env = {k: v for k, v in os.environ.items() if k not in ("UV_LOCKED", "UV_FROZEN")}
    with tempfile.TemporaryDirectory(prefix="mf-audit-") as tmp:
        target = Path(tmp) / "constraints_audit.py"
        target.write_text(script(requires_python, deps), encoding="utf-8", newline="\n")
        print(f"auditing {len(deps)} pins from {constraints.name}", flush=True)
        # cwd is the throwaway directory: the project's own uv settings must not apply.
        res = subprocess.run(  # noqa: S603
            [uv, "audit", "--script", target.name, "--preview-features", "audit-command"],
            cwd=tmp,
            env=env,
            check=False,
            timeout=300,
        )
    return 0 if res.returncode == 0 else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("constraints", type=Path)
    parser.add_argument("--requires-python", default=">=3.13")
    args = parser.parse_args(argv)
    try:
        return audit(args.constraints, args.requires_python)
    except (CannotAudit, subprocess.TimeoutExpired) as exc:
        print(f"cannot audit: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
