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
        reads = {
            "uv": "uv.lock",
            "github-actions": ".github/workflows/ci.yml",
            "docker-compose": "docker-compose.yml",
        }
        found = updates()
        self.assertEqual(set(found), set(reads))
        for ecosystem, directory in found.items():
            self.assertTrue((REPO / directory.lstrip("/") / reads[ecosystem]).is_file(), ecosystem)

    def test_every_ecosystem_is_scheduled(self) -> None:
        self.assertEqual(len(re.findall(r"^    schedule:\n      interval: weekly$", TEXT, re.M)), 3)

    def test_commit_message_prefixes_are_conventional(self) -> None:
        found = re.findall(
            r"^  - package-ecosystem: (\S+)\n(?:    .*\n|      .*\n)*?    commit-message:\n      prefix: (\S+)$",
            TEXT,
            re.M,
        )
        self.assertEqual(
            dict(found),
            {"uv": "chore(deps)", "github-actions": "ci(deps)", "docker-compose": "ci(deps)"},
        )
        self.assertEqual(TEXT.count("commit-message:"), 3)
