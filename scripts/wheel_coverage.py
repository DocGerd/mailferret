#!/usr/bin/env python3
"""Check that every locked runtime package has a wheel for each supported target (A§9.2).

Stdlib only. The plugin launches with `--no-build`, so a package without a wheel for the user's
platform and interpreter fails at start. Over `uv.lock`, every package reachable from the root
project's runtime dependencies (dev groups excluded; edge markers evaluated per target) that is
not pure Python needs a wheel for each target:

  platform     Linux x86_64 and aarch64 (manylinux), Windows x86_64, macOS arm64 (A§5)
  interpreter  every minor in the `test` matrix of ci.yml (GIL build), and from
               FREE_THREADED_FROM on the free-threaded build, which uv may select (A§9.2)

Known gaps are listed in KNOWN_GAPS. A listed gap that is covered fails too, so the list cannot
go stale.

Exit: 0 ok, 1 gaps, 2 cannot check.
"""

from __future__ import annotations

import argparse
import importlib.util
import re
import sys
import tomllib
from pathlib import Path

PLATFORMS = {
    "linux-x86_64": (re.compile(r"manylinux.*_x86_64"),),
    "linux-aarch64": (re.compile(r"manylinux.*_aarch64"),),
    "windows-x86_64": (re.compile(r"win_amd64"),),
    "macos-arm64": (re.compile(r"macosx_\d+_\d+_(arm64|universal2)"),),
}
SYS_PLATFORM = {
    "linux-x86_64": "linux",
    "linux-aarch64": "linux",
    "windows-x86_64": "win32",
    "macos-arm64": "darwin",
}
PLATFORM_SYSTEM = {"linux": "Linux", "win32": "Windows", "darwin": "Darwin"}
MACHINE = {
    "linux-x86_64": "x86_64",
    "linux-aarch64": "aarch64",
    "windows-x86_64": "AMD64",
    "macos-arm64": "arm64",
}
# 3.14 is the first minor with supported free-threaded builds, and the first uv selects.
FREE_THREADED_FROM = 14
# abi3t (PEP 803) exists from CPython 3.15.
ABI3T_FROM = 15
# (package, platform, interpreter): no wheel exists. A§9.2 describes the user-visible effect.
KNOWN_GAPS = {
    ("pywin32", "windows-x86_64", "3.14t"),
    ("pywin32", "windows-x86_64", "3.15t"),
}

SCRIPTS = Path(__file__).resolve().parent


class CannotCheck(Exception):
    pass


def ci_minors(text: str) -> list[int]:
    # `python3 -I` puts no script directory on sys.path, so load the sibling by path.
    spec = importlib.util.spec_from_file_location("plugin_versions", SCRIPTS / "plugin_versions.py")
    if spec is None or spec.loader is None:
        raise CannotCheck("scripts/plugin_versions.py not loadable")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    try:
        minors: list[int] = module.ci_minors(text)
    except module.CannotCheck as exc:
        raise CannotCheck(str(exc)) from exc
    return minors


def canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


# --- environment markers (the forms uv writes into a lock) ---------------------------------

TOKEN = re.compile(
    r"\s*(?:(?P<op>===|==|!=|<=|>=|~=|<|>)|(?P<paren>[()])|(?P<str>'[^']*'|\"[^\"]*\")"
    r"|(?P<word>[A-Za-z_][A-Za-z0-9_.]*))"
)


def tokenize(marker: str) -> list[tuple[str, str]]:
    tokens, pos = [], 0
    marker = marker.rstrip()
    while pos < len(marker):
        m = TOKEN.match(marker, pos)
        if not m:
            raise CannotCheck(f"marker {marker!r}: cannot parse at {marker[pos:]!r}")
        kind = m.lastgroup or ""
        tokens.append((kind, m[kind]))
        pos = m.end()
    return tokens


def version_tuple(text: str) -> tuple[int, ...]:
    if not re.fullmatch(r"[0-9]+(\.[0-9]+)*", text):
        raise CannotCheck(f"marker version {text!r} is not dotted numbers")
    return tuple(int(p) for p in text.split("."))


def compare(op: str, left: object, right: str) -> bool:
    if isinstance(left, tuple):
        a, b = left, version_tuple(right)
        n = max(len(a), len(b))
        a, b = a + (0,) * (n - len(a)), b + (0,) * (n - len(b))
        ordered = {"<": a < b, "<=": a <= b, ">": a > b, ">=": a >= b}
        table = {"==": a == b, "===": a == b, "!=": a != b, **ordered}
    else:
        table = {"==": left == right, "===": left == right, "!=": left != right}
    if op not in table:
        raise CannotCheck(f"marker operator {op!r} on {left!r}")
    return table[op]


def environment(platform: str, minor: int, micro: int, free_threaded: bool) -> dict[str, object]:
    sysp = SYS_PLATFORM[platform]
    return {
        "sys_platform": sysp,
        "platform_system": PLATFORM_SYSTEM[sysp],
        "os_name": "nt" if sysp == "win32" else "posix",
        "platform_machine": MACHINE[platform],
        "implementation_name": "cpython",
        "platform_python_implementation": "CPython",
        "python_full_version": (3, minor, micro),
        "python_version": (3, minor),
        "free_threaded": free_threaded,
    }


def evaluate(marker: str, env: dict[str, object]) -> bool:
    tokens = tokenize(marker)
    pos = 0

    def peek() -> tuple[str, str] | None:
        return tokens[pos] if pos < len(tokens) else None

    def operand() -> tuple[bool, object]:
        """(is a literal, value)"""
        nonlocal pos
        tok = peek()
        if tok is None:
            raise CannotCheck(f"marker {marker!r}: unexpected end")
        pos += 1
        if tok[0] == "str":
            return True, tok[1][1:-1]
        if tok[0] == "word" and tok[1] in env:
            return False, env[tok[1]]
        raise CannotCheck(f"marker {marker!r}: unsupported variable {tok[1]!r}")

    def atom() -> bool:
        nonlocal pos
        tok = peek()
        if tok == ("paren", "("):
            pos += 1
            value = expr()
            if peek() != ("paren", ")"):
                raise CannotCheck(f"marker {marker!r}: missing )")
            pos += 1
            return value
        left_literal, left = operand()
        tok = peek()
        if tok is None or tok[0] != "op":
            raise CannotCheck(f"marker {marker!r}: expected an operator")
        pos += 1
        right_literal, right = operand()
        if left_literal or not right_literal:
            raise CannotCheck(f"marker {marker!r}: expected `variable op 'literal'`")
        return compare(tok[1], left, str(right))

    def conj() -> bool:
        nonlocal pos
        value = atom()
        while peek() == ("word", "and"):
            pos += 1
            value = atom() and value
        return value

    def expr() -> bool:
        nonlocal pos
        value = conj()
        while peek() == ("word", "or"):
            pos += 1
            value = conj() or value
        return value

    result = expr()
    if pos != len(tokens):
        raise CannotCheck(f"marker {marker!r}: trailing input")
    return result


def holds(marker: str | None, platform: str, minor: int, free_threaded: bool) -> bool:
    if marker is None:
        return True
    # A marker that reads the micro version must agree for every micro, or it is not decidable here.
    results = {evaluate(marker, environment(platform, minor, m, free_threaded)) for m in (0, 99)}
    if len(results) != 1:
        raise CannotCheck(f"marker {marker!r} depends on the micro version")
    return results.pop()


# --- lock graph ----------------------------------------------------------------------------


def packages(lock: dict[str, object]) -> dict[str, dict[str, object]]:
    found: dict[str, dict[str, object]] = {}
    for entry in lock.get("package", []):  # type: ignore[attr-defined]
        found[canonical(entry["name"])] = entry
    return found


def root_name(lock: dict[str, object], pkgs: dict[str, dict[str, object]]) -> str:
    roots = [
        n
        for n, p in pkgs.items()
        if isinstance(p.get("source"), dict)
        and ("editable" in p["source"] or "virtual" in p["source"])  # type: ignore[operator]
    ]
    if len(roots) != 1:
        raise CannotCheck(f"uv.lock: expected one root project, found {sorted(roots)}")
    return roots[0]


def runtime_closure(
    pkgs: dict[str, dict[str, object]], root: str, platform: str, minor: int, ft: bool
) -> set[str]:
    """Packages reachable from the root's `dependencies` for one target, extras followed."""
    wanted: dict[str, set[str]] = {root: set()}
    todo = [root]
    while todo:
        name = todo.pop()
        entry = pkgs[name]
        edges = list(entry.get("dependencies", []))  # type: ignore[call-overload]
        optional = entry.get("optional-dependencies", {})
        for extra in wanted[name]:
            edges += optional.get(extra, [])  # type: ignore[union-attr]
        for edge in edges:
            dep = canonical(edge["name"])
            if dep not in pkgs:
                raise CannotCheck(f"uv.lock: {name} depends on {dep}, which is not locked")
            if not holds(edge.get("marker"), platform, minor, ft):
                continue
            extras = set(edge.get("extra", []))
            if dep not in wanted or not extras <= wanted[dep]:
                wanted.setdefault(dep, set()).update(extras)
                todo.append(dep)
    return set(wanted) - {root}


# --- wheel tags ----------------------------------------------------------------------------


def wheel_tags(filename: str) -> list[tuple[str, str, str]]:
    stem = filename[:-4] if filename.endswith(".whl") else filename
    parts = stem.split("-")
    if len(parts) < 5:
        raise CannotCheck(f"not a wheel filename: {filename}")
    py, abi, plat = parts[-3:]
    return [(p, a, t) for p in py.split(".") for a in abi.split(".") for t in plat.split(".")]


def wheel_names(entry: dict[str, object]) -> list[str]:
    names = []
    for wheel in entry.get("wheels", []):  # type: ignore[attr-defined]
        loc = wheel.get("url") or wheel.get("path") or ""
        names.append(loc.rsplit("/", 1)[-1])
    return names


def is_pure(names: list[str]) -> bool:
    return bool(names) and all(t == "any" for n in names for _, _, t in wheel_tags(n))


def covers(tags: list[tuple[str, str, str]], platform: str, minor: int, ft: bool) -> bool:
    for py, abi, plat in tags:
        if plat != "any" and not any(p.fullmatch(plat) for p in PLATFORMS[platform]):
            continue
        if abi == "none" and re.fullmatch(r"py3[0-9]*", py):
            return True
        m = re.fullmatch(r"cp3(\d+)", py)
        if not m:
            continue
        built = int(m[1])
        if not ft and (
            (abi == f"cp3{minor}" and built == minor) or (abi == "abi3" and built <= minor)
        ):
            return True
        if ft and (
            (abi == f"cp3{minor}t" and built == minor)
            or (abi == "abi3t" and ABI3T_FROM <= built <= minor)
        ):
            return True
    return False


def interpreters(minors: list[int]) -> list[tuple[str, int, bool]]:
    legs = [(f"3.{m}", m, False) for m in minors]
    legs += [(f"3.{m}t", m, True) for m in minors if m >= FREE_THREADED_FROM]
    return legs


def gaps(
    lock: dict[str, object],
    minors: list[int],
    known: frozenset[tuple[str, str, str]] | set[tuple[str, str, str]] = frozenset(KNOWN_GAPS),
) -> tuple[list[str], list[str]]:
    """(missing wheels, stale KNOWN_GAPS entries), as readable lines."""
    pkgs = packages(lock)
    root = root_name(lock, pkgs)
    missing: set[tuple[str, str, str]] = set()
    for platform in PLATFORMS:
        for label, minor, ft in interpreters(minors):
            for name in sorted(runtime_closure(pkgs, root, platform, minor, ft)):
                names = wheel_names(pkgs[name])
                if is_pure(names):
                    continue
                if not names or not any(covers(wheel_tags(n), platform, minor, ft) for n in names):
                    missing.add((name, platform, label))
    stale = sorted(known - missing)
    unknown = sorted(missing - known)
    return (
        [f"{n}: no wheel for {p}, python {i}" for n, p, i in unknown],
        [f"{n}: KNOWN_GAPS lists {p}, python {i}, which is not a gap" for n, p, i in stale],
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--repo", type=Path, default=SCRIPTS.parent)
    args = parser.parse_args(argv)
    repo = args.repo.resolve()
    try:
        minors = ci_minors((repo / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
        lock = tomllib.loads((repo / "uv.lock").read_text(encoding="utf-8"))
        missing, stale = gaps(lock, minors)
    except (OSError, tomllib.TOMLDecodeError, CannotCheck) as exc:
        print(f"cannot check: {exc}", file=sys.stderr)
        return 2
    for line in [*missing, *stale]:
        print(line, file=sys.stderr)
    if missing or stale:
        return 1
    print("wheel coverage ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
