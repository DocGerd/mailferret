#!/usr/bin/env python3
"""Run the exact plugin launch command with `--version` (A§9.2). Stdlib only.

  constraints  export the constraints file of this checkout's lock (as `generate` does for a tag)
  run          spawn `uvx` with the A§9.2 args, `serve` replaced by `--version`, the way a client
               does: argv list, no shell, so `<`, `>` and `,` in the `--python` range reach uvx
               as they are. The working directory is empty and every `UV_*` variable except
               `UV_PYTHON_DOWNLOADS` is dropped, so no project or user setting applies. Each attempt
               has its own cache, so a stale index answer is not reused.

`--wheel` replaces the `mailferret==X.Y.Z` after `--from` with a local wheel (before publishing).
`--expect-minor` and `--expect-uv` fail the run when the interpreter uv would pick, or uv itself,
is not the one the job intended to test.
Exit: 0 ok, 1 the launch failed or printed the wrong version, 2 cannot run.
"""

from __future__ import annotations

import argparse
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
from pathlib import Path
from types import ModuleType

SCRIPTS = Path(__file__).resolve().parent
KEEP_UV = ("UV_PYTHON_DOWNLOADS",)


class CannotRun(Exception):
    pass


def plugin_versions() -> ModuleType:
    # `python3 -I` puts no script directory on sys.path, so load the sibling by path.
    spec = importlib.util.spec_from_file_location("plugin_versions", SCRIPTS / "plugin_versions.py")
    if spec is None or spec.loader is None:
        raise CannotRun("scripts/plugin_versions.py not loadable")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def launch_args(repo: Path, version: str, constraints: Path, wheel: Path | None) -> list[str]:
    pv = plugin_versions()
    try:
        pyproject = (repo / "pyproject.toml").read_text(encoding="utf-8")
        ci = (repo / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        args: list[str] = pv.launch_args(
            version, pv.requires_floor(pyproject), pv.ci_minors(ci)[-1] + 1
        )
    except (OSError, pv.CannotCheck) as exc:
        raise CannotRun(str(exc)) from exc
    args = [a.replace("${CLAUDE_PLUGIN_ROOT}", str(constraints.parent)) for a in args]
    if args[-1] != "serve":
        raise CannotRun("the A§9.2 args do not end in `serve`")
    args[-1] = "--version"
    if wheel is not None:
        i = args.index("--from") + 1
        if args[i] != f"mailferret=={version}":
            raise CannotRun(f"--from {args[i]!r} is not the pin")
        args[i] = str(wheel.resolve())
    return args


def clean_env(cache: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("UV_") or k in KEEP_UV}
    env["UV_CACHE_DIR"] = str(cache)
    return env


def which(tool: str) -> str:
    exe = shutil.which(tool)
    if exe is None:
        raise CannotRun(f"{tool} not found on PATH")
    return exe


def run_checked(
    argv: list[str], cwd: Path, env: dict[str, str]
) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(  # noqa: S603
            argv,
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            stdin=subprocess.DEVNULL,
            check=False,
            timeout=600,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CannotRun(f"{argv[0]}: {exc}") from exc


def check_uv(expect_uv: str | None, expect_minor: int | None, python_range: str, cwd: Path) -> None:
    env = clean_env(cwd / "cache-probe")
    uv = which("uv")
    if expect_uv is not None:
        out = run_checked([uv, "--no-config", "--version"], cwd, env).stdout.split()
        if out[:2] != ["uv", expect_uv]:
            raise CannotRun(f"uv is {' '.join(out[:2])!r}, expected 'uv {expect_uv}'")
    if expect_minor is not None:
        found = run_checked(
            [uv, "--no-config", "python", "find", "--no-project", python_range], cwd, env
        )
        if found.returncode != 0:
            raise CannotRun(f"no interpreter for {python_range}: {found.stderr.strip()}")
        probe = (
            "import sys, sysconfig;"
            "print(sys.version_info[1], bool(sysconfig.get_config_var('Py_GIL_DISABLED')))"
        )
        shown = run_checked([found.stdout.strip(), "-c", probe], cwd, env).stdout.split()
        if shown != [str(expect_minor), "False"]:
            raise CannotRun(
                f"uv picks 3.{shown[0] if shown else '?'} (free-threaded: "
                f"{shown[1] if shown[1:] else '?'}), expected the 3.{expect_minor} GIL build"
            )


def smoke(args: argparse.Namespace) -> int:
    repo = args.repo.resolve()
    try:
        constraints = args.constraints.resolve()
        if constraints.name != "constraints.txt" or not constraints.is_file():
            raise CannotRun(f"{constraints} is not a constraints.txt file")
        argv_tail = launch_args(repo, args.version, constraints, args.wheel)
        python_range = argv_tail[argv_tail.index("--python") + 1]
        uvx = which("uvx")
        for attempt in range(1, args.attempts + 1):
            with tempfile.TemporaryDirectory(prefix="mf-smoke-") as tmp:
                cwd = Path(tmp)
                check_uv(args.expect_uv, args.expect_minor, python_range, cwd)
                res = run_checked([uvx, "--no-config", *argv_tail], cwd, clean_env(cwd / "cache"))
            shown = res.stdout.strip()
            if res.returncode == 0 and re.search(rf"\bversion {re.escape(args.version)}$", shown):
                print(shown)
                return 0
            print(
                f"attempt {attempt}: exit {res.returncode}, stdout {shown!r}\n{res.stderr.strip()}",
                file=sys.stderr,
            )
            if attempt < args.attempts:
                time.sleep(args.wait)
        return 1
    except CannotRun as exc:
        print(f"cannot run: {exc}", file=sys.stderr)
        return 2


def export_constraints(args: argparse.Namespace) -> int:
    pv = plugin_versions()
    repo = args.repo.resolve()
    try:
        text = pv.working_export(repo)
        args.out.write_text(text, encoding="utf-8", newline="\n")
    except (OSError, pv.CannotCheck) as exc:
        print(f"cannot run: {exc}", file=sys.stderr)
        return 2
    print(f"wrote {args.out}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--repo", type=Path, default=SCRIPTS.parent)
    sub = parser.add_subparsers(dest="command", required=True)
    exp = sub.add_parser("constraints")
    exp.add_argument("--out", type=Path, required=True)
    exp.set_defaults(func=export_constraints)
    run = sub.add_parser("run")
    run.add_argument("--version", help="X.Y.Z, default: the pyproject version")
    run.add_argument("--constraints", type=Path, required=True)
    run.add_argument("--wheel", type=Path)
    run.add_argument("--expect-minor", type=int)
    run.add_argument("--expect-uv")
    run.add_argument("--attempts", type=int, default=1)
    run.add_argument("--wait", type=float, default=30.0)
    run.set_defaults(func=smoke)
    args = parser.parse_args(argv)
    if args.command == "run":
        if args.version is None:
            try:
                project = tomllib.loads((args.repo / "pyproject.toml").read_text(encoding="utf-8"))
                args.version = project["project"]["version"]
            except (OSError, KeyError, tomllib.TOMLDecodeError) as exc:
                parser.error(f"no --version and no pyproject version: {exc}")
        if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", args.version):
            parser.error("--version is not X.Y.Z")
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
