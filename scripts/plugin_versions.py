#!/usr/bin/env python3
"""Generate the constraints files and check the plugin version set (A§9.4). Stdlib only.

  check     every mailferret pin under plugin/ equals plugin.json `version`, which is
            <= the pyproject version; plugin/.mcp.json args are the A§9.2 launch, with the
            `--python` range from the release's requires-python floor to its newest CI
            test-matrix minor + 1, as does every other `--python` launch string under plugin/;
            plugin/constraints.txt equals the export of the lock
            src/mailferret/registration/constraints.txt (the wheel's copy) equals the export of the
            working-tree lock
  generate  write both constraints files; `--version X.Y.Z` first retargets plugin.json, every
            pin under plugin/ and the `--python` range to that release (the post-release bump)

The lock (with pyproject.toml and ci.yml) is the one at tag v<plugin version>. Pre-release (a
full clone with no v* tag at all) the working-tree lock is used instead, and the marketplace
must list no plugin. Any other missing tag, or a shallow clone, fails.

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
MINOR = re.compile(r"3\.(0|[1-9][0-9]*)")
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


CI = ".github/workflows/ci.yml"
# The wheel's own copy (A§9.4): always the export of the working-tree lock, not the plugin tag's.
PACKAGED = "src/mailferret/registration/constraints.txt"


def working_export(repo: Path) -> str:
    try:
        return export(
            (repo / "pyproject.toml").read_text(encoding="utf-8"),
            (repo / "uv.lock").read_text(encoding="utf-8"),
        )
    except OSError as exc:
        raise CannotCheck(str(exc)) from exc


def lock_source(repo: Path, version: str) -> tuple[str, str, str, str]:
    """(label, pyproject, uv.lock, ci.yml) texts of the release the plugin version refers to."""
    if run(["git", "rev-parse", "--is-shallow-repository"], repo).strip() != "false":
        raise CannotCheck("shallow clone: release tags cannot be trusted to be complete")
    tags = run(["git", "tag", "--list", "v*"], repo).split()
    tag = f"v{version}"
    names = ("pyproject.toml", "uv.lock", CI)
    if tag in tags:
        return (f"tag {tag}", *(run(["git", "show", f"refs/tags/{tag}:{n}"], repo) for n in names))
    if tags:
        raise CannotCheck(f"tag {tag} not found, but release tags exist")
    try:
        return (
            "working-tree uv.lock (pre-release: no v* tag)",
            *((repo / n).read_text(encoding="utf-8") for n in names),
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


def test_job(text: str) -> str:
    job = re.search(r"^  test:\n(.*?)(?=^  \S|\Z)", text, re.MULTILINE | re.DOTALL)
    if not job:
        raise CannotCheck("ci.yml: no test job")
    body = job[1]
    if re.search(r"^[ \t]*exclude:", body, re.MULTILINE):
        raise CannotCheck("ci.yml: the test matrix has `exclude:` entries, which are not parsed")
    if re.search(r"^[ \t-]*include:[ \t]*\S", body, re.MULTILINE):
        raise CannotCheck("ci.yml: the test matrix has a flow-style `include:`; use a block list")
    if "{" in re.sub(r"\$\{\{.*?\}\}", "", body):
        raise CannotCheck(
            "ci.yml: the test job has a flow-style `{...}` mapping, which is not parsed"
        )
    return body


def axis(job: str, key: str) -> tuple[list[str], list[str]]:
    """(the items of the single `key: [...]` list, the scalar `key: x` values) of the job."""
    lists, scalars = [], []
    for value in re.findall(rf"^[ \t-]*{key}:[ \t]*(.*?)[ \t]*$", job, re.MULTILINE):
        if "#" in value:
            raise CannotCheck(f"ci.yml: a test `{key}:` line has a trailing comment")
        if not value:
            raise CannotCheck(f"ci.yml: the test `{key}:` list is multi-line; use `[...]`")
        if value.startswith("["):
            if not value.endswith("]"):
                raise CannotCheck(f"ci.yml: the test `{key}:` list is not a one-line `[...]`")
            lists.append([v.strip().strip("\"'") for v in value[1:-1].split(",")])
        else:
            scalars.append(value.strip("\"'"))
    if len(lists) != 1:
        raise CannotCheck(f"ci.yml: the test job has {len(lists)} `{key}: [...]` lists, not one")
    return lists[0], scalars


def ci_minors(text: str) -> list[int]:
    """The CPython minors of the `test` job's matrix in ci.yml; free-threaded legs add none."""
    items, scalars = axis(test_job(text), "python")
    minors = []
    for item in items:
        m = MINOR.fullmatch(item)
        if not m:
            raise CannotCheck(f"ci.yml: test matrix python {item!r} is not 3.N")
        minors.append(int(m[1]))
    for item in scalars:
        m = re.fullmatch(r"3\.(0|[1-9][0-9]*)t", item)
        if not m or int(m[1]) not in minors:
            raise CannotCheck(f"ci.yml: test python {item!r} is not a free-threaded matrix minor")
    return sorted(minors)


def ci_oses(text: str) -> list[str]:
    """The runner images of the `test` job's `os: [...]` axis."""
    return axis(test_job(text), "os")[0]


OS_FAMILIES = ("ubuntu", "windows", "macos")
# A `--python` argument: `=`, whitespace (newlines, `\` continuations) or a `, ` pair (JSON, Python
# lists), then a quoted or bare value; the flag itself may be quoted or in inline code. An
# unterminated quote leaves `close` unset; a backslash before a quote is JSON escaping. Both check
# and retarget use it. The bare value is a run
# of non-delimiters minus its trailing `.;:,` (a lone punctuation run keeps its first character):
# no lookahead, so the scan stays linear.
PYTHON_ARG = re.compile(
    r"--python\\?[\"'`]?(?:=|\s*,\s*|[\s\\]+)"
    r"(?P<q>\\?[\"'`])?+"
    r"(?P<v>(?(q)[^\"'`\n\\]*|(?:[^\s\"'`)\\]*[^\s\"'`)\\.;:,]|[.;:,])))"
    r"(?(q)(?P<close>(?P=q))?)"
)
RANGE = re.compile(r">=3\.[0-9]+,<3\.[0-9]+")
PROSE = re.compile(r"[A-Za-z][A-Za-z-]*")  # a bare word is prose (`--python alone`), not a value


def launch_args(version: str, lo: int, cap: int) -> list[str]:
    """The A§9.2 args, with `cap` the first excluded minor."""
    return [
        "--no-build",
        "--python",
        f">=3.{lo},<3.{cap}",
        "--constraints",
        "${CLAUDE_PLUGIN_ROOT}/constraints.txt",
        "--from",
        f"mailferret=={version}",
        "mailferret",
        "serve",
    ]


def requires_floor(pyproject: str) -> int:
    floor = tomllib.loads(pyproject).get("project", {}).get("requires-python")
    m = re.fullmatch(r">=3\.(0|[1-9][0-9]*)", floor) if isinstance(floor, str) else None
    if not m:
        raise CannotCheck(f"pyproject.toml: requires-python {floor!r} is not >=3.N")
    return int(m[1])


def python_range_errors(plugin: Path, expected: str) -> list[str]:
    """One error per file under plugin/ (bar plugin/.mcp.json, checked as JSON) with a `--python`
    value other than `expected`, quoted or bare; only a bare word (prose) is skipped."""
    errors = []
    for path in sorted(p for p in plugin.rglob("*") if p.is_file()):
        rel = path.relative_to(plugin.parent).as_posix()
        if rel == "plugin/.mcp.json":
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise CannotCheck(f"{rel}: unreadable ({exc})") from exc
        bad = []
        for m in PYTHON_ARG.finditer(text):
            quoted = m["q"] is not None
            if not quoted and PROSE.fullmatch(m["v"]):
                continue
            if m["v"] != expected or (quoted and m["close"] is None):
                bad.append(m["v"])
        if bad:
            shown = ", ".join(dict.fromkeys(repr(v) for v in bad))
            errors.append(f"{rel}: --python range {shown} != {expected}")
    return errors


def nested_launch_errors(plugin: Path, expected: dict[str, object]) -> list[str]:
    """One error per server under any `.mcp.json` below plugin/ (bar plugin/.mcp.json) that names
    mailferret but is not the A§9.2 launch; an unreadable or non-object file is an error too."""
    errors = []
    for path in sorted(plugin.rglob(".mcp.json")):
        rel = path.relative_to(plugin.parent).as_posix()
        if rel == "plugin/.mcp.json":
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            errors.append(f"{rel}: unreadable ({exc})")
            continue
        servers = data.get("mcpServers") if isinstance(data, dict) else None
        if not isinstance(servers, dict):
            errors.append(f"{rel}: no mcpServers object")
            continue
        errors += [
            f"{rel}: launch {json.dumps(server)} != {json.dumps(expected)}"
            for server in servers.values()
            if server != expected and "mailferret" in json.dumps(server).lower()
        ]
    return errors


def launch_errors(repo: Path, version: str, pyproject: str, ci: str) -> list[str]:
    lo, minors = requires_floor(pyproject), ci_minors(ci)
    errors = []
    if minors != list(range(lo, minors[-1] + 1)):
        errors.append(f"ci.yml: test matrix minors {minors} skip a minor from 3.{lo} on")
    oses = ci_oses(ci)
    errors += [
        f"ci.yml: the test os axis {oses} has no {family} runner (A§5)"
        for family in OS_FAMILIES
        if not any(o.startswith(family) for o in oses)
    ]
    expected = {"command": "uvx", "args": launch_args(version, lo, minors[-1] + 1)}
    servers = read_json(repo / "plugin" / ".mcp.json").get("mcpServers")
    actual = servers.get("mailferret") if isinstance(servers, dict) else None
    if actual != expected:
        errors.append(f"plugin/.mcp.json: launch {json.dumps(actual)} != {json.dumps(expected)}")
    errors += nested_launch_errors(repo / "plugin", expected)
    return errors + python_range_errors(repo / "plugin", f">=3.{lo},<3.{minors[-1] + 1}")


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

    label, lock_pyproject, lock, ci = lock_source(repo, version)
    errors += launch_errors(repo, version, lock_pyproject, ci)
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
    packaged = repo / PACKAGED
    if (packaged.read_bytes() if packaged.is_file() else b"") != working_export(repo).encode():
        errors.append(
            f"{PACKAGED} differs from the export of the working-tree uv.lock; "
            "run scripts/plugin_versions.py generate"
        )
    print(f"lock source: {label}")
    return errors


def retarget(repo: Path, version: str) -> None:
    """Point plugin.json, every pin under plugin/ and the `--python` range at release `version`."""
    current = plugin_version(repo)
    if parse_version(version, "--version") < parse_version(current, "plugin.json"):
        raise CannotCheck(f"--version {version} is older than plugin.json version {current}")
    _, pyproject, _, ci = lock_source(repo, version)
    lo, minors = requires_floor(pyproject), ci_minors(ci)
    python_range = f">=3.{lo},<3.{minors[-1] + 1}"
    plugin_id = f"@{read_json(repo / '.claude-plugin' / 'marketplace.json').get('name')}"

    def python_arg(m: re.Match[str]) -> str:
        if not RANGE.fullmatch(m["v"]) or (m["q"] and not m["close"]):
            return m[0]
        return m[0][: m.start("v") - m.start(0)] + python_range + m[0][m.end("v") - m.start(0) :]

    def pin(m: re.Match[str]) -> str:
        if m[1] + m[2] == plugin_id or m[1] not in ("==", "@"):
            return m[0]
        return m[0][: m.start(2) - m.start(0)] + version

    manifest = repo / "plugin" / ".claude-plugin" / "plugin.json"
    text, count = re.subn(
        r'("version"[ \t]*:[ \t]*")[^"]*(")', rf"\g<1>{version}\g<2>", manifest.read_text("utf-8")
    )
    if count != 1:
        raise CannotCheck("plugin.json: expected one version field")
    manifest.write_text(text, encoding="utf-8", newline="\n")
    for path in sorted(p for p in (repo / "plugin").rglob("*") if p.is_file()):
        if path == repo / "plugin" / "constraints.txt":
            continue
        try:
            old = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise CannotCheck(f"{path.name}: unreadable ({exc})") from exc
        new = PIN.sub(pin, old)
        if path == repo / "plugin" / ".mcp.json":
            new = RANGE.sub(python_range, new)
        else:
            new = PYTHON_ARG.sub(python_arg, new)
        if new != old:
            path.write_text(new, encoding="utf-8", newline="\n")


def generate(repo: Path, version: str | None = None) -> None:
    if version is not None:
        retarget(repo, version)
        print(f"retargeted plugin/ to {version}")
    label, lock_pyproject, lock, _ = lock_source(repo, plugin_version(repo))
    out = repo / "plugin" / "constraints.txt"
    out.write_text(export(lock_pyproject, lock), encoding="utf-8", newline="\n")
    print(f"wrote {out.relative_to(repo).as_posix()} from the {label}")
    packaged = repo / PACKAGED
    packaged.parent.mkdir(parents=True, exist_ok=True)
    packaged.write_text(working_export(repo), encoding="utf-8", newline="\n")
    print(f"wrote {PACKAGED} from the working-tree uv.lock")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("command", choices=["check", "generate"])
    parser.add_argument(
        "--version", help="generate: first retarget plugin.json, the pins and the range to X.Y.Z"
    )
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args(argv)
    repo = args.repo.resolve()
    try:
        if args.command == "generate":
            generate(repo, args.version)
            return 0
        if args.version:
            parser.error("--version belongs to generate")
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
