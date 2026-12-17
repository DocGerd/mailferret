"""scripts/release_check.py: a broken changelog.py is "cannot check", never a traceback."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from tests.tooling.support import REPO

SCRIPT = REPO / "scripts" / "release_check.py"

BROKEN = {
    "syntax": "def (:\n",
    "import": "import mf_no_such_module_for_test\n",
    "raise": "raise RuntimeError('boom')\n",
    "oserror": "raise OSError('unreadable')\n",
    "exit": "raise SystemExit(0)\n",
    "empty": "",
}


@pytest.mark.parametrize("kind", sorted(BROKEN))
def test_a_broken_changelog_script_is_cannot_check(tmp_path: Path, kind: str) -> None:
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "release_check.py").write_text(SCRIPT.read_text(encoding="utf-8"), encoding="utf-8")
    (scripts / "changelog.py").write_text(BROKEN[kind], encoding="utf-8")
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "pyproject.toml").write_text('[project]\nversion = "9.9.9"\n', encoding="utf-8")
    (repo / "CHANGELOG.md").write_text("# Changelog\n", encoding="utf-8")
    res = subprocess.run(
        [sys.executable, "-I", str(scripts / "release_check.py"), "--tag", "v1.2.3"]
        + ["--repo", str(repo)],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert res.returncode == 2, res.stderr
    assert "cannot check" in res.stderr
    assert "Traceback" not in res.stderr
