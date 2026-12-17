#!/usr/bin/env python3
"""Gate a release tag before anything is built or published (A§9.4). Stdlib only.

The tag is strictly `vX.Y.Z`, equals the pyproject version, and its commit is reachable from the
default branch, CHANGELOG.md has a non-empty section for it and no changelog fragment is pending. Exit: 0 ok, 1 refused, 2 cannot check.
"""

from __future__ import annotations

import argparse
import importlib.util
import re
import subprocess
import sys
import tomllib
from pathlib import Path
from types import ModuleType

TAG = re.compile(r"v((0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*))")


class CannotCheck(Exception):
    pass


def load_changelog() -> ModuleType:
    path = Path(__file__).resolve().with_name("changelog.py")
    spec = importlib.util.spec_from_file_location("mf_changelog", path)
    if spec is None or spec.loader is None:
        raise CannotCheck(f"cannot load {path.name}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    except (Exception, SystemExit) as exc:
        raise CannotCheck(f"cannot load {path.name}: {exc!r}") from exc
    if not all(hasattr(module, n) for n in ("notes", "ChangelogError")):
        raise CannotCheck(f"{path.name} lacks notes or ChangelogError")
    return module


def changelog_errors(repo: Path, version: str) -> list[str]:
    try:
        (repo / "CHANGELOG.md").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise CannotCheck(f"CHANGELOG.md: {exc}") from exc
    changelog = load_changelog()
    errors = []
    try:
        changelog.notes(repo, version)  # the exact lookup the release notes use
    except changelog.ChangelogError as exc:
        errors += exc.problems
    fragments = repo / "changelog.d"
    if fragments.is_dir():
        pending = sorted(p.name for p in fragments.iterdir() if p.name != "README.md")
        errors += [
            f"changelog.d/{n} is pending: fold it with scripts/changelog.py" for n in pending
        ]
    return errors


def git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(  # noqa: S603
            ["git", *args],  # noqa: S607
            cwd=repo,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CannotCheck(f"git {args[0]}: {exc}") from exc


def check(repo: Path, tag: str, main_ref: str) -> list[str]:
    m = TAG.fullmatch(tag)
    if not m:
        return [f"tag {tag!r} is not vX.Y.Z"]
    try:
        project = tomllib.loads((repo / "pyproject.toml").read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise CannotCheck(f"pyproject.toml: {exc}") from exc
    errors = []
    version = project.get("project", {}).get("version")
    if version != m[1]:
        errors.append(f"tag {tag} != pyproject version {version!r}")
    errors += changelog_errors(repo, m[1])
    if git(repo, "rev-parse", "--is-shallow-repository").stdout.strip() != "false":
        raise CannotCheck("shallow clone: reachability cannot be decided")
    if git(repo, "rev-parse", "--verify", "--quiet", f"{main_ref}^{{commit}}").returncode != 0:
        raise CannotCheck(f"{main_ref} not found")
    head = git(repo, "rev-parse", "--verify", "HEAD^{commit}").stdout.strip()
    tagged = git(repo, "rev-parse", "--verify", "--quiet", f"refs/tags/{tag}^{{commit}}")
    if tagged.returncode == 0 and tagged.stdout.strip() != head:
        errors.append(f"checked-out commit is not the commit of tag {tag}")
    if git(repo, "merge-base", "--is-ancestor", head, main_ref).returncode != 0:
        errors.append(f"commit {head[:12]} is not reachable from {main_ref}")
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--tag", required=True)
    parser.add_argument("--main-ref", default="origin/main")
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args(argv)
    try:
        errors = check(args.repo.resolve(), args.tag, args.main_ref)
    except CannotCheck as exc:
        print(f"cannot check: {exc}", file=sys.stderr)
        return 2
    for err in errors:
        print(err, file=sys.stderr)
    if not errors:
        print(f"release {args.tag} ok")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
