"""Content-hygiene regressions seen from the query layer (#14, cluster 9)."""

from __future__ import annotations

import subprocess
import sys

_PROBE = """
import sys, types
import mailferret
stub = types.ModuleType("mailferret.query")
stub.__path__ = [mailferret.__path__[0] + "/query"]
sys.modules["mailferret.query"] = stub
import mailferret.query.message_text
loaded = {"mailferret.content.pdf_host", "mailferret.content.extractors"} & set(sys.modules)
print(sorted(loaded))
"""


def test_the_body_path_does_not_load_the_pdf_host() -> None:
    """``query/__init__`` is bypassed: it imports the attachment tools, which do need the host."""
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-I", "-c", _PROBE], capture_output=True, text=True, timeout=60
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "[]"
