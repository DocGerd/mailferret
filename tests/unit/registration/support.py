from __future__ import annotations

import contextlib
import os
import stat
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from mailferret.registration.runtime import Services

VERSION = "9.9.9"
posix_only = pytest.mark.skipif(os.name != "posix", reason="POSIX shell and modes")
unprivileged = pytest.mark.skipif(
    os.name != "posix" or os.geteuid() == 0, reason="modes do not bind root"
)


def script(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    path.chmod(stat.S_IRWXU)
    return path


def fake_claude(
    root: Path, *, plugins: str = "[]", add_exit: int = 0, add_error: str = "denied by test"
) -> Path:
    """Fake `claude`: `add-json` fails unless a backup of the scope's file already exists."""
    log = root / "claude.log"
    user_file = root / "home" / ".claude.json"
    project_file = root / "project" / ".mcp.json"
    for name in ("home", "project"):
        (root / name).mkdir(exist_ok=True)
    return script(
        root / "bin" / "claude",
        f"""\
case "$1 $2" in
"plugin list") printf '%s' '{plugins}'; exit 0;;
"mcp add-json")
  {{ printf '%s\\n' "$PWD"; printf '%s\\n' "$@"; }} > "{log}"
  for f in "{user_file}" "{project_file}"; do
    if [ -e "$f" ] && ! ls "$f".*.bak >/dev/null 2>&1; then echo "no backup" >&2; exit 9; fi
  done
  echo "stdout noise"; echo "{add_error}" >&2; exit {add_exit};;
esac
exit 3
""",
    )


def services(root: Path, **overrides: Any) -> Services:
    base: dict[str, Any] = {
        "data_dir": root / "data",
        "home": root / "home",
        "cwd": root / "project",
        "env": {},
        "platform": "linux",
        "version": VERSION,
        "which": tools_of(),
        "is_release": lambda _v: True,
        "persistent": lambda: None,
        "user": lambda: "tester",
        "wsl_mount": root / "mnt",
    }
    (root / "home").mkdir(exist_ok=True)
    (root / "project").mkdir(exist_ok=True)
    base.update(overrides)
    return Services(**base)


def tools_of(**paths: Path) -> Callable[..., str | None]:
    return lambda name, path=None: str(paths[name]) if name in paths else None


def fifo_refused(fifo: Path, call: Callable[[], object], exc: type[BaseException]) -> None:
    """Run `call` on a FIFO; it must raise `exc` promptly instead of blocking in open/read."""
    os.mkfifo(fifo)
    outcome: list[BaseException | None] = []

    def target() -> None:
        try:
            call()
            outcome.append(None)
        except BaseException as err:
            outcome.append(err)

    worker = threading.Thread(target=target, daemon=True)
    worker.start()
    worker.join(5)
    blocked = worker.is_alive()
    if blocked:
        with contextlib.suppress(OSError):
            os.close(os.open(fifo, os.O_RDWR | os.O_NONBLOCK))
        worker.join(5)
    assert not blocked, "the FIFO was opened and blocked the caller"
    assert len(outcome) == 1 and isinstance(outcome[0], exc)
