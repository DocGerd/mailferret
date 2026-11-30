from __future__ import annotations

import subprocess
import sys

from mailferret.content.pdf_host import WORKER_MODULE, worker_argv
from mailferret.credentials.probe import PROBE_ARGV
from mailferret.limits import Limits
from mailferret.subproc import isolated_module_argv


def test_argv_is_python_isolated_module_then_args() -> None:
    assert isolated_module_argv("pkg.mod", ["--a", "1"]) == [
        sys.executable,
        "-I",
        "-m",
        "pkg.mod",
        "--a",
        "1",
    ]
    assert isolated_module_argv("pkg.mod") == [sys.executable, "-I", "-m", "pkg.mod"]


def test_both_helpers_launch_through_it() -> None:
    assert list(PROBE_ARGV[:3]) == [sys.executable, "-I", "-m"]
    assert worker_argv(Limits())[:4] == [sys.executable, "-I", "-m", WORKER_MODULE]


def test_isolated_mode_implies_no_user_site() -> None:
    code = "import sys; print(sys.flags.isolated, sys.flags.no_user_site)"
    out = subprocess.run(  # noqa: S603
        [sys.executable, "-I", "-c", code],
        capture_output=True,
        text=True,
        check=True,
        stdin=subprocess.DEVNULL,
    ).stdout
    assert out.split() == ["1", "1"]
