#!/usr/bin/env python3
"""Audit the exact set of a constraints file with `uv audit` (T-13, DF16). Stdlib only.

`uv audit` takes a project or a PEP 723 script, not a constraints file, so the pins become the
`dependencies` of a throwaway script. Every pin is exact, so the script resolves to the file's set.
Exit: 0 clean, 1 a finding, 2 cannot audit. `uv audit` exits 1 for a finding but also for a failed
resolution, so exit 1 counts as a finding only when its own summary line reports one; every other
non-zero exit (a network outage is 2) cannot audit.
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


ANSI = re.compile(r"\x1b\[[0-9;]*m")
INLINE_COMMENT = re.compile(r"\s+#.*")
SUMMARY = re.compile(
    r"^Found (no|\d+) known vulnerabilit\w+ and (no|\d+) adverse project status\w*", re.MULTILINE
)


class CannotAudit(Exception):
    pass


def pins(text: str) -> list[str]:
    found = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        line = INLINE_COMMENT.sub("", line)
        if not PIN.fullmatch(line):
            raise CannotAudit(f"not an exact pin: {line!r}")
        found.append(line)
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


def reports_finding(output: str) -> bool:
    m = SUMMARY.search(ANSI.sub("", output))
    return m is not None and any(g != "no" and int(g) > 0 for g in m.groups())


def audit(constraints: Path, requires_python: str) -> int:
    uv = shutil.which("uv")
    if uv is None:
        raise CannotAudit("uv not found on PATH")
    try:
        deps = pins(constraints.read_text(encoding="utf-8"))
    except OSError as exc:
        raise CannotAudit(str(exc)) from exc
    env = {k: v for k, v in os.environ.items() if k not in ("UV_LOCKED", "UV_FROZEN")}
    env["NO_COLOR"] = "1"
    with tempfile.TemporaryDirectory(prefix="mf-audit-") as tmp:
        target = Path(tmp) / "constraints_audit.py"
        target.write_text(script(requires_python, deps), encoding="utf-8", newline="\n")
        print(f"auditing {len(deps)} pins from {constraints.name}", flush=True)
        # cwd is the throwaway directory: the project's own uv settings must not apply.
        res = subprocess.run(  # noqa: S603
            [
                uv,
                "--no-config",
                "audit",
                "--script",
                target.name,
                "--preview-features",
                "audit-command",
            ],
            cwd=tmp,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=300,
        )
    sys.stdout.write(res.stdout or "")
    sys.stderr.write(res.stderr or "")
    if res.returncode == 0:
        return 0
    if res.returncode == 1 and reports_finding(f"{res.stdout}\n{res.stderr}"):
        return 1
    raise CannotAudit(f"uv audit exited {res.returncode} without reporting a finding")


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
