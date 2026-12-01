#!/usr/bin/env python3
"""Check the built distributions before they are published or smoke-tested (A§9.2, A§9.4).

Stdlib only. dist/ holds exactly the wheel and the sdist of the version. The wheel is pure Python
(the launch is `--no-build`), carries the console script and the right metadata, and ships every
non-Python file of the package byte for byte, the constraints copy `register` reads included.
Exit: 0 ok, 1 findings, 2 cannot check.
"""

from __future__ import annotations

import argparse
import re
import sys
import tomllib
import zipfile
from pathlib import Path

PACKAGE = "mailferret"


class CannotCheck(Exception):
    pass


def package_data(src: Path) -> dict[str, bytes]:
    root = src / PACKAGE
    if not root.is_dir():
        raise CannotCheck(f"{root} is not a directory")
    return {
        p.relative_to(src).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file() and p.suffix not in (".py", ".pyc") and "__pycache__" not in p.parts
    }


def wheel_errors(
    wheel: Path, version: str, requires_python: str, data: dict[str, bytes]
) -> list[str]:
    errors = []
    if wheel.name != f"{PACKAGE}-{version}-py3-none-any.whl":
        errors.append(f"{wheel.name}: not the pure py3-none-any wheel of {version}")
    try:
        with zipfile.ZipFile(wheel) as zf:
            members = {n: zf.read(n) for n in zf.namelist() if not n.endswith("/")}
    except (OSError, zipfile.BadZipFile) as exc:
        raise CannotCheck(f"{wheel.name}: {exc}") from exc
    for required in ("__init__.py", "py.typed"):
        if f"{PACKAGE}/{required}" not in members:
            errors.append(f"{wheel.name}: no {PACKAGE}/{required}")
    for name, content in data.items():
        if name not in members:
            errors.append(f"{wheel.name}: package data {name} is not shipped")
        elif members[name] != content:
            errors.append(f"{wheel.name}: package data {name} differs from the source tree")
    dist_info = f"{PACKAGE}-{version}.dist-info"
    meta = members.get(f"{dist_info}/METADATA", b"").decode("utf-8", "replace")
    for field, want in (
        ("Name", PACKAGE),
        ("Version", version),
        ("Requires-Python", requires_python),
    ):
        if not re.search(rf"^{field}: {re.escape(want)}\s*$", meta, re.MULTILINE):
            errors.append(f"{wheel.name}: METADATA has no `{field}: {want}`")
    scripts = members.get(f"{dist_info}/entry_points.txt", b"").decode("utf-8", "replace")
    if not re.search(rf"^{PACKAGE}\s*=\s*{PACKAGE}\.cli:main\s*$", scripts, re.MULTILINE):
        errors.append(f"{wheel.name}: no `{PACKAGE}` console script")
    return errors


def check(repo: Path, dist: Path, version: str | None) -> list[str]:
    try:
        project = tomllib.loads((repo / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    except (OSError, KeyError, tomllib.TOMLDecodeError) as exc:
        raise CannotCheck(f"pyproject.toml: {exc}") from exc
    version = version or project["version"]
    if version != project["version"]:
        return [f"version {version} != pyproject version {project['version']}"]
    files = (
        sorted(p.name for p in dist.iterdir() if p.name != ".gitignore") if dist.is_dir() else []
    )
    sdist = f"{PACKAGE}-{version}.tar.gz"
    wheels = [f for f in files if f.endswith(".whl")]
    errors = []
    if sdist not in files:
        errors.append(f"{dist}: no {sdist}")
    if len(wheels) != 1:
        errors.append(f"{dist}: expected one wheel, found {wheels}")
    extra = [f for f in files if f != sdist and f not in wheels]
    if extra:
        errors.append(f"{dist}: unexpected files {extra}")
    if len(wheels) == 1:
        errors += wheel_errors(
            dist / wheels[0], version, project["requires-python"], package_data(repo / "src")
        )
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--dist", type=Path, default=Path("dist"))
    parser.add_argument("--version", help="default: the pyproject version")
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args(argv)
    try:
        errors = check(args.repo.resolve(), args.dist, args.version)
    except CannotCheck as exc:
        print(f"cannot check: {exc}", file=sys.stderr)
        return 2
    for err in errors:
        print(err, file=sys.stderr)
    if not errors:
        print("dist ok")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
