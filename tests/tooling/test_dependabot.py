""".github/dependabot.yml covers every ecosystem the repository ships (T-13); line-based, no YAML dependency."""

from __future__ import annotations

import re
import unittest

from .support import REPO

TEXT = (REPO / ".github" / "dependabot.yml").read_text(encoding="utf-8")


def updates() -> dict[str, str]:
    """Ecosystem -> directory."""
    found = re.findall(
        r"^  - package-ecosystem: (\S+)\n    directory: (\S+)$",
        TEXT,
        re.M,
    )
    assert len(found) == TEXT.count("package-ecosystem:")
    return dict(found)


class DependabotTest(unittest.TestCase):
    def test_the_ecosystems_and_directories_are_pinned(self) -> None:
        self.assertEqual(
            updates(),
            {"uv": "/", "github-actions": "/", "docker-compose": "/tests/integration"},
        )

    def test_every_directory_holds_what_its_ecosystem_reads(self) -> None:
        compose = REPO / "tests" / "integration" / "docker-compose.yml"
        self.assertTrue(compose.is_file())
        self.assertTrue((REPO / "uv.lock").is_file())
        self.assertTrue((REPO / ".github" / "workflows" / "ci.yml").is_file())

    def test_every_ecosystem_is_scheduled(self) -> None:
        self.assertEqual(len(re.findall(r"^    schedule:\n      interval: weekly$", TEXT, re.M)), 3)
