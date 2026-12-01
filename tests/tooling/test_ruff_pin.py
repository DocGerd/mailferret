""".claude/hooks/ruff_fix.py pins the ruff version that uv.lock locks."""

from __future__ import annotations

import re
import tomllib
import unittest

from .support import REPO


class RuffPin(unittest.TestCase):
    def test_pin_matches_lock(self) -> None:
        lock = tomllib.loads((REPO / "uv.lock").read_text())
        locked = next(p["version"] for p in lock["package"] if p["name"] == "ruff")
        m = re.search(r'"ruff@([^"]+)"', (REPO / ".claude" / "hooks" / "ruff_fix.py").read_text())
        assert m is not None
        self.assertEqual(m.group(1), locked)


if __name__ == "__main__":
    unittest.main()
