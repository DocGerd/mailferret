#!/usr/bin/env python3
"""Generate plugin/constraints.txt and check the plugin version set (A§9.4). Stdlib only.

  check     every mailferret pin under plugin/ equals plugin.json `version`, which is
            <= the pyproject version; plugin/constraints.txt equals the export of the lock
  generate  write plugin/constraints.txt from that lock

The lock is the one at tag v<plugin version>. Pre-release (a full clone with no v* tag
at all) the working-tree lock is used instead, and the marketplace must list no plugin.
Any other missing tag, or a shallow clone, fails.

Exit: 0 ok, 1 mismatch, 2 cannot check.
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
import tomllib
from pathlib import Path

EXPORT_ARGS = ["export", "--frozen", "--no-config", "--no-dev", "--no-emit-project", "--no-hashes"]
VERSION = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
# `@` is uvx's `mailferret@X.Y.Z`, a direct reference, or the plugin id `mailferret@<marketplace>`.
PIN = re.compile(
    r"mailferret(?:[ \t]*\[[^\]\n]*\])?[ \t]*"
    r"(===|==|~=|!=|<=|>=|<|>|@)[ \t]*([^\s\"',;)\]]*)",
    re.IGNORECASE,
)


class CannotCheck(Exception):
    pass


def parse_version(text: str, where: str) -> tuple[int, int, int]:
    m = VERSION.fullmatch(text)
    if not m:
        raise CannotCheck(f"{where}: version {text!r} is not X.Y.Z")
    return int(m[1]), int(m[2]), int(m[3])


def clean_env() -> dict[str, str]:
    # A hook in a linked worktree exports GIT_DIR; UV_LOCKED and friends change export behaviour.
    return {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "UV_"))}


def run(args: list[str], cwd: Path) -> str:
    exe = shutil.which(args[0])
    if exe is None:
        raise CannotCheck(f"{args[0]} not found on PATH")
    res = subprocess.run(  # noqa: S603
        [exe, *args[1:]],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=clean_env(),
        timeout=120,
        check=False,
    )
    if res.returncode != 0:
        raise CannotCheck(f"{' '.join(args)} failed: {res.stderr.strip()}")
    return res.stdout


def read_json(path: Path) -> dict[str, object]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CannotCheck(f"{path.name}: {exc}") from exc
    if not isinstance(data, dict):
        raise CannotCheck(f"{path.name}: not a JSON object")
    return data


def plugin_version(repo: Path) -> str:
    version = read_json(repo / "plugin" / ".claude-plugin" / "plugin.json").get("version")
    if not isinstance(version, str):
        raise CannotCheck("plugin.json: no string version")
    parse_version(version, "plugin.json")
    return version


def lock_source(repo: Path, version: str) -> tuple[str, str, str]:
    """(label, pyproject text, uv.lock text) of the lock the plugin version refers to."""
    if run(["git", "rev-parse", "--is-shallow-repository"], repo).strip() != "false":
        raise CannotCheck("shallow clone: release tags cannot be trusted to be complete")
    tags = run(["git", "tag", "--list", "v*"], repo).split()
    tag = f"v{version}"
    if tag in tags:
        return (
            f"tag {tag}",
            run(["git", "show", f"refs/tags/{tag}:pyproject.toml"], repo),
            run(["git", "show", f"refs/tags/{tag}:uv.lock"], repo),
        )
    if tags:
        raise CannotCheck(f"tag {tag} not found, but release tags exist")
    try:
        return (
            "working-tree uv.lock (pre-release: no v* tag)",
            (repo / "pyproject.toml").read_text(encoding="utf-8"),
            (repo / "uv.lock").read_text(encoding="utf-8"),
        )
    except OSError as exc:
        raise CannotCheck(str(exc)) from exc


def export(pyproject: str, lock: str) -> str:
    with tempfile.TemporaryDirectory(prefix="mf-export-") as tmp:
        root = Path(tmp)
        (root / "pyproject.toml").write_text(pyproject, encoding="utf-8", newline="\n")
        (root / "uv.lock").write_text(lock, encoding="utf-8", newline="\n")
        return run(["uv", *EXPORT_ARGS], root)


def pins(plugin: Path) -> list[tuple[str, str, str]]:
    found = []
    for path in sorted(p for p in plugin.rglob("*") if p.is_file()):
        rel = path.relative_to(plugin.parent).as_posix()
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise CannotCheck(f"{rel}: unreadable ({exc})") from exc
        found += [(rel, m[1], m[2]) for m in PIN.finditer(text)]
    return found


def check(repo: Path) -> list[str]:
    errors = []
    version = plugin_version(repo)
    plugin_v = parse_version(version, "plugin.json")
    pyproject = tomllib.loads((repo / "pyproject.toml").read_text(encoding="utf-8"))
    project_version = pyproject.get("project", {}).get("version")
    if not isinstance(project_version, str):
        raise CannotCheck("pyproject.toml: no string project.version")
    if plugin_v > parse_version(project_version, "pyproject.toml"):
        errors.append(f"plugin.json version {version} > pyproject version {project_version}")

    marketplace = read_json(repo / ".claude-plugin" / "marketplace.json")
    plugin_id = f"@{marketplace.get('name')}"
    found = [p for p in pins(repo / "plugin") if p[1] + p[2] != plugin_id]
    if not any(rel == "plugin/.mcp.json" for rel, _, _ in found):
        errors.append("plugin/.mcp.json: no mailferret pin")
    for rel, op, pinned in found:
        if op not in ("==", "@") or pinned != version:
            errors.append(f"{rel}: pin mailferret{op}{pinned} != mailferret=={version}")

    label, lock_pyproject, lock = lock_source(repo, version)
    if label.startswith("working-tree"):
        listed = marketplace.get("plugins")
        if listed != []:
            errors.append("marketplace.json lists a plugin before the first release (A§9.4)")
    constraints = repo / "plugin" / "constraints.txt"
    expected = export(lock_pyproject, lock).encode("utf-8")
    actual = constraints.read_bytes() if constraints.is_file() else b""
    if actual != expected:
        errors.append(
            f"plugin/constraints.txt differs from the export of the {label}; "
            "run scripts/plugin_versions.py generate"
        )
    print(f"lock source: {label}")
    return errors


def generate(repo: Path) -> None:
    label, lock_pyproject, lock = lock_source(repo, plugin_version(repo))
    out = repo / "plugin" / "constraints.txt"
    out.write_text(export(lock_pyproject, lock), encoding="utf-8", newline="\n")
    print(f"wrote {out.relative_to(repo).as_posix()} from the {label}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("command", choices=["check", "generate"])
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args(argv)
    repo = args.repo.resolve()
    try:
        if args.command == "generate":
            generate(repo)
            return 0
        errors = check(repo)
    except CannotCheck as exc:
        print(f"cannot check: {exc}", file=sys.stderr)
        return 2
    for err in errors:
        print(err, file=sys.stderr)
    if not errors:
        print("plugin version set ok")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
