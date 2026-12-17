"""scripts/changelog.py: fragment and CHANGELOG checks, release folding, release notes."""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from .support import REPO

SCRIPT = REPO / "scripts" / "changelog.py"

spec = importlib.util.spec_from_file_location("mf_changelog_under_test", SCRIPT)
assert spec and spec.loader
changelog_mod = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = changelog_mod
spec.loader.exec_module(changelog_mod)

BASE = "https://example.com/org/repo"

CHANGELOG = f"""# Changelog

Intro.

## [Unreleased]

## [0.2.0] - 2026-02-01

### Security

- Old security line (#3).

### Added

- Old added line (#2).

## [0.1.0] - 2026-01-01

### Added

- First (#1).

[Unreleased]: {BASE}/compare/v0.2.0...HEAD
[0.2.0]: {BASE}/compare/v0.1.0...v0.2.0
[0.1.0]: {BASE}/releases/tag/v0.1.0
"""


class Case(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="mf-changelog-")).resolve()
        self.addCleanup(shutil.rmtree, self.root, True)
        (self.root / "changelog.d").mkdir()
        (self.root / "changelog.d" / "README.md").write_text("readme\n")
        self.changelog(CHANGELOG)

    def changelog(self, text: str) -> None:
        (self.root / "CHANGELOG.md").write_text(text)

    def fragment(self, name: str, body: str) -> Path:
        path = self.root / "changelog.d" / name
        path.write_text(body)
        return path

    def run_script(self, *args: str, root: Path | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["python3", "-I", str(SCRIPT), "--root", str(root or self.root), *args],
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )

    def text(self) -> str:
        return (self.root / "CHANGELOG.md").read_text()

    def fragments(self) -> list[str]:
        return sorted(p.name for p in (self.root / "changelog.d").iterdir())


class Check(Case):
    def refused(self, *needles: str) -> None:
        res = self.run_script("--check")
        self.assertEqual(res.returncode, 1, res.stdout)
        for needle in needles:
            self.assertIn(needle, res.stderr)

    def test_a_clean_tree_passes(self) -> None:
        self.fragment("12.fixed.md", "Fixes it (#12).\n")
        self.fragment("12-2.added.md", "Adds it (#12).")
        res = self.run_script("--check")
        self.assertEqual((res.returncode, res.stderr), (0, ""))

    def test_a_missing_fragment_dir_passes(self) -> None:
        shutil.rmtree(self.root / "changelog.d")
        self.assertEqual(self.run_script("--check").returncode, 0)

    def test_bad_fragment_names(self) -> None:
        for name in (
            "fix.fixed.md",
            "12.bogus.md",
            "12.Fixed.md",
            "12.fixed.txt",
            "12-.fixed.md",
            ".gitkeep",
        ):
            with self.subTest(name=name):
                path = self.fragment(name, "Text (#12).\n")
                self.refused(name)
                path.unlink()

    def test_bad_fragment_bodies(self) -> None:
        bodies = {
            "": "empty",
            "\n": "empty",
            "- Text (#12).\n": "list marker",
            "# Text (#12).\n": "list marker",
            "One (#12).\nTwo (#12).\n": "one line",
            "No reference.\n": "reference",
            "Trailing space (#12). \n": "surrounding space",
            " Leading (#12).\n": "surrounding space",
            "Not at the end (#12) more\n": "reference",
        }
        for body, needle in bodies.items():
            with self.subTest(body=body):
                path = self.fragment("12.fixed.md", body)
                self.refused("12.fixed.md", needle)
                path.unlink()

    def test_reference_forms_pass(self) -> None:
        cases = (
            ("1.fixed.md", "A (#1)."),
            ("1.fixed.md", "A (#1)"),
            ("273.fixed.md", "A (#273, #275)."),
            ("275-2.fixed.md", "A (#273, #275)."),
            ("255.fixed.md", "A (#255-#257, #260)."),
            ("260.fixed.md", "A (#255-#257, #260)."),
        )
        for name, body in cases:
            with self.subTest(name=name, body=body):
                path = self.fragment(name, body)
                self.assertEqual(self.run_script("--check").returncode, 0)
                path.unlink()

    def test_the_file_number_must_be_referenced(self) -> None:
        cases = (
            ("12.fixed.md", "A (#13)."),
            ("12-2.fixed.md", "A (#13)."),
            ("12.fixed.md", "A (#120, #112)."),
            ("256.fixed.md", "A (#255-#257, #260)."),
            ("12.fixed.md", "Mentions #12 (#13)."),
            ("12.fixed.md", "A (#12) (#13)."),
        )
        for name, body in cases:
            with self.subTest(name=name, body=body):
                path = self.fragment(name, body)
                self.refused(
                    f"changelog.d/{name}", "file number", f"(#{name.split('.')[0].split('-')[0]})"
                )
                path.unlink()

    def test_a_malformed_category_heading_is_refused_in_every_section(self) -> None:
        for heading in ("### Deprecated ", "### ", "###Added", "#### Added"):
            for old, label in (
                ("## [Unreleased]\n", "Unreleased"),
                ("## [0.1.0] - 2026-01-01\n", "0.1.0"),
            ):
                with self.subTest(heading=heading, label=label):
                    self.changelog(CHANGELOG.replace(old, f"{old}\n{heading}\n\n- A (#1).\n", 1))
                    self.refused(f"[{label}] has a malformed category heading")

    def test_a_huge_reference_is_a_problem_not_a_traceback(self) -> None:
        self.fragment("12.fixed.md", f"A (#{'9' * 5000}).")
        self.refused("changelog.d/12.fixed.md", "file number")
        self.fragment("12.fixed.md", "A (#12).")
        self.fragment(f"{'9' * 200}.fixed.md", "A (#12).")
        self.refused("file number")

    def test_a_qualified_reference_does_not_count(self) -> None:
        for body in ("A (#13, other/repo#12).", "A (#13, repo#12).", "A (#13, x#12)."):
            with self.subTest(body=body):
                path = self.fragment("12.fixed.md", body)
                self.refused("changelog.d/12.fixed.md", "file number")
                path.unlink()
        self.fragment("12.fixed.md", "A (#12, other/repo#13).")
        self.assertEqual(self.run_script("--check").returncode, 0)

    def test_leading_zeros_compare_as_numbers(self) -> None:
        self.fragment("012.fixed.md", "A (#12).")
        self.assertEqual(self.run_script("--check").returncode, 0)

    def test_unicode_line_separators_are_refused(self) -> None:
        for sep in ("\u2028", "\u0085", "\u2029", "\x0b", "\x0c", "\x1c"):
            with self.subTest(sep=repr(sep)):
                path = self.fragment("12.fixed.md", f"One{sep}Two (#12).")
                self.refused("12.fixed.md", "one line")
                path.unlink()

    def test_an_empty_category_heading_is_refused_in_every_section(self) -> None:
        for old, new, label in (
            ("## [Unreleased]\n", "## [Unreleased]\n\n### Fixed\n", "Unreleased"),
            ("### Added\n\n- First (#1).\n", "### Added\n\n", "0.1.0"),
            ("### Security\n\n- Old security line (#3).\n", "### Security\n", "0.2.0"),
        ):
            with self.subTest(label=label):
                self.changelog(CHANGELOG.replace(old, new, 1))
                self.refused(f"[{label}] has no bullet under ###")

    def test_unreleased_is_required_and_first(self) -> None:
        self.changelog(CHANGELOG.replace("## [Unreleased]\n\n", ""))
        self.refused("first section must be [Unreleased]")

    def test_duplicate_category_heading(self) -> None:
        self.changelog(CHANGELOG.replace("### Security", "### Added"))
        self.refused("[0.2.0] has more than one ### Added")

    def test_unknown_category_heading(self) -> None:
        self.changelog(CHANGELOG.replace("### Security", "### Misc"))
        self.refused("unknown category ### Misc")

    def test_old_sections_may_use_any_category_order(self) -> None:
        self.assertLess(CHANGELOG.index("### Security"), CHANGELOG.index("### Added"))
        self.assertEqual(self.run_script("--check").returncode, 0)

    def test_version_headings(self) -> None:
        for old, new, needle in (
            ("[0.2.0] - 2026-02-01", "[0.2.0]", "valid ` - YYYY-MM-DD` date"),
            ("[0.2.0] - 2026-02-01", "[0.2.0] - 2026-13-01", "valid ` - YYYY-MM-DD` date"),
            ("[0.2.0] - 2026-02-01", "[v0.2.0] - 2026-02-01", "is not X.Y.Z"),
            ("[Unreleased]\n\n##", "[Unreleased] - 2026-02-01\n\n##", "takes no date"),
        ):
            with self.subTest(new=new):
                self.changelog(CHANGELOG.replace(old, new, 1))
                self.refused(needle)

    def test_versions_must_descend(self) -> None:
        self.changelog(
            CHANGELOG.replace("[0.1.0] - 2026", "[0.3.0] - 2026").replace("v0.1.0", "v0.3.0")
        )
        self.refused("newest first")

    def test_missing_extra_and_wrong_links(self) -> None:
        cases = (
            (f"[0.1.0]: {BASE}/releases/tag/v0.1.0\n", "", "no link definition for [0.1.0]"),
            ("", "[9.9.9]: https://example.com/x\n", "link definition [9.9.9] has no section"),
            (f"compare/v0.2.0...HEAD", "compare/v0.1.0...HEAD", "[Unreleased] link is"),
            (f"compare/v0.1.0...v0.2.0", "compare/v0.0.9...v0.2.0", "[0.2.0] link is"),
            (f"releases/tag/v0.1.0", "compare/v0.0.1...v0.1.0", "[0.1.0] link is"),
        )
        for old, new, needle in cases:
            with self.subTest(needle=needle):
                text = CHANGELOG.replace(old, new) if old else CHANGELOG + new
                self.changelog(text)
                self.refused(needle)

    def test_duplicate_link_definition(self) -> None:
        self.changelog(CHANGELOG + f"[0.1.0]: {BASE}/releases/tag/v0.1.0\n")
        self.refused("duplicate link definition [0.1.0]")

    def test_unreadable_changelog(self) -> None:
        (self.root / "CHANGELOG.md").unlink()
        self.refused("CHANGELOG.md")

    def test_the_repository_changelog_passes(self) -> None:
        res = self.run_script("--check", root=REPO)
        self.assertEqual((res.returncode, res.stderr), (0, ""))


class Release(Case):
    def release(
        self, version: str = "0.3.0", date: str = "2026-03-01"
    ) -> subprocess.CompletedProcess[str]:
        return self.run_script("--release", version, "--date", date)

    def test_folds_in_category_order_with_links_and_deletes_fragments(self) -> None:
        self.fragment("20.security.md", "Sec (#20).\n")
        self.fragment("21.fixed.md", "Fix (#21).\n")
        self.fragment("5.added.md", "Add five (#5).\n")
        self.fragment("5-2.added.md", "Add five b (#5).\n")
        self.fragment("22.removed.md", "Rem (#22).\n")
        res = self.release()
        self.assertEqual((res.returncode, res.stderr), (0, ""))
        new = f"""\
## [Unreleased]

## [0.3.0] - 2026-03-01

### Added

- Add five (#5).
- Add five b (#5).

### Removed

- Rem (#22).

### Fixed

- Fix (#21).

### Security

- Sec (#20).

## [0.2.0] - 2026-02-01
"""
        self.assertIn(new, self.text())
        self.assertTrue(
            self.text().endswith(
                CHANGELOG[CHANGELOG.index("[Unreleased]: ") :]
                .replace(f"compare/v0.2.0...HEAD", "compare/v0.3.0...HEAD")
                .replace(f"[0.2.0]:", f"[0.3.0]: {BASE}/compare/v0.2.0...v0.3.0\n[0.2.0]:")
            )
        )
        self.assertEqual(self.fragments(), ["README.md"])
        self.assertEqual(self.run_script("--check").returncode, 0)

    def test_older_sections_are_kept_verbatim(self) -> None:
        self.fragment("20.fixed.md", "Fix (#20).\n")
        self.assertEqual(self.release().returncode, 0)
        self.assertIn(
            CHANGELOG[CHANGELOG.index("## [0.2.0]") : CHANGELOG.index("[Unreleased]: ")],
            self.text(),
        )

    def test_merges_hand_written_unreleased_bullets_first(self) -> None:
        self.changelog(
            CHANGELOG.replace(
                "## [Unreleased]\n",
                "## [Unreleased]\n\n### Fixed\n\n- Hand written\n  continued (#9).\n\n### Added\n\n- Hand added (#8).\n",
            )
        )
        self.fragment("20.fixed.md", "Fragment fix (#20).\n")
        self.assertEqual(self.release().returncode, 0)
        text = self.text()
        self.assertIn(
            "### Added\n\n- Hand added (#8).\n\n### Fixed\n\n- Hand written\n  continued (#9).\n- Fragment fix (#20).\n\n",
            text,
        )
        self.assertTrue(text.index("## [Unreleased]\n\n## [0.3.0]") >= 0)

    def test_unreleased_only_release(self) -> None:
        self.changelog(
            CHANGELOG.replace(
                "## [Unreleased]\n", "## [Unreleased]\n\n### Changed\n\n- Only (#9).\n"
            )
        )
        self.assertEqual(self.release().returncode, 0)
        self.assertIn("## [0.3.0] - 2026-03-01\n\n### Changed\n\n- Only (#9).\n", self.text())

    def test_an_underivable_repository_url_is_refused(self) -> None:
        self.changelog(
            f"# Changelog\n\n## [Unreleased]\n\n### Added\n\n- A (#1).\n\n[Unreleased]: {BASE}\n"
        )
        res = self.release("0.1.0")
        self.assertEqual(res.returncode, 1)
        self.assertIn("compare/vX.Y.Z...HEAD", res.stderr)
        self.assertIn("- A (#1).", self.text())

    def test_default_date_is_today(self) -> None:
        self.fragment("20.fixed.md", "Fix (#20).\n")
        res = self.run_script("--release", "0.3.0")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertRegex(self.text(), r"## \[0\.3\.0\] - \d{4}-\d{2}-\d{2}\n")

    def refused(self, needle: str, version: str = "0.3.0", date: str = "2026-03-01") -> None:
        before = self.text()
        res = self.release(version, date)
        self.assertEqual(res.returncode, 1, res.stdout)
        self.assertIn(needle, res.stderr)
        self.assertEqual(self.text(), before)
        self.assertIn("20.fixed.md", self.fragments())

    def test_refusals_change_nothing(self) -> None:
        self.fragment("20.fixed.md", "Fix (#20).\n")
        self.refused("not X.Y.Z", version="v0.3.0")
        self.refused("not X.Y.Z", version="0.3")
        self.refused("not YYYY-MM-DD", date="2026-02-30")
        self.refused("not newer", version="0.2.0")
        self.refused("not newer", version="0.1.5")

    def test_an_invalid_fragment_blocks_the_release(self) -> None:
        self.fragment("20.fixed.md", "Fix (#20).\n")
        self.fragment("21.fixed.md", "no reference\n")
        before = self.text()
        res = self.release()
        self.assertEqual(res.returncode, 1)
        self.assertIn("21.fixed.md", res.stderr)
        self.assertEqual(self.text(), before)
        self.assertIn("20.fixed.md", self.fragments())

    def test_nothing_to_release(self) -> None:
        res = self.release()
        self.assertEqual(res.returncode, 1)
        self.assertIn("nothing to release", res.stderr)

    def test_unparsable_unreleased_content_is_refused(self) -> None:
        self.changelog(CHANGELOG.replace("## [Unreleased]\n", "## [Unreleased]\n\nstray text\n"))
        self.fragment("20.fixed.md", "Fix (#20).\n")
        res = self.release()
        self.assertEqual(res.returncode, 1)
        self.assertIn("unparsable", res.stderr)
        self.assertIn("20.fixed.md", self.fragments())

    def test_date_needs_release(self) -> None:
        res = self.run_script("--check", "--date", "2026-03-01")
        self.assertEqual(res.returncode, 1)
        self.assertIn("--date only goes with --release", res.stderr)

    def test_a_file_number_mismatch_blocks_the_release(self) -> None:
        self.fragment("20.fixed.md", "Fix (#20).\n")
        self.fragment("21.fixed.md", "Fix (#22).\n")
        before = self.text()
        res = self.release()
        self.assertEqual(res.returncode, 1)
        self.assertIn("changelog.d/21.fixed.md", res.stderr)
        self.assertEqual(self.text(), before)
        self.assertIn("20.fixed.md", self.fragments())

    def test_a_hand_written_empty_heading_blocks_the_release(self) -> None:
        self.changelog(CHANGELOG.replace("## [Unreleased]\n", "## [Unreleased]\n\n### Fixed\n"))
        self.fragment("20.fixed.md", "Fix (#20).\n")
        before = self.text()
        res = self.release()
        self.assertEqual(res.returncode, 1)
        self.assertIn("no bullet under ### Fixed", res.stderr)
        self.assertEqual(self.text(), before)
        self.assertIn("20.fixed.md", self.fragments())


class Symlinks(Case):
    def setUp(self) -> None:
        super().setUp()
        self.outside = Path(tempfile.mkdtemp(prefix="mf-changelog-out-")).resolve()
        self.addCleanup(shutil.rmtree, self.outside, True)
        self.fragment("20.fixed.md", "Fix (#20).\n")
        probe = self.outside / "probe"
        try:
            probe.symlink_to(self.outside)
        except OSError:
            self.skipTest("symlinks unsupported")
        probe.unlink()

    def snapshot(self, path: Path) -> dict[str, str]:
        return {
            str(p.relative_to(path)): p.read_text() for p in sorted(path.rglob("*")) if p.is_file()
        }

    def refused(self, name: str) -> None:
        res = self.run_script("--release", "0.3.0", "--date", "2026-03-01")
        self.assertEqual(res.returncode, 1, res.stdout)
        self.assertIn(f"{name}: is a symlink", res.stderr)

    def test_a_symlinked_fragment(self) -> None:
        target = self.outside / "21.fixed.md"
        target.write_text("Fix (#21).\n")
        (self.root / "changelog.d" / "21.fixed.md").symlink_to(target)
        before = self.snapshot(self.root)
        self.refused("21.fixed.md")
        self.assertEqual(self.snapshot(self.root), before)
        self.assertEqual(target.read_text(), "Fix (#21).\n")

    def test_a_symlinked_fragment_directory(self) -> None:
        real = self.outside / "changelog.d"
        shutil.move(str(self.root / "changelog.d"), real)
        (self.root / "changelog.d").symlink_to(real)
        before = self.snapshot(self.outside)
        self.refused("changelog.d")
        self.assertEqual(self.snapshot(self.outside), before)
        self.assertEqual(self.text(), CHANGELOG)

    def test_a_symlinked_changelog(self) -> None:
        target = self.outside / "CHANGELOG.md"
        target.write_text(CHANGELOG)
        (self.root / "CHANGELOG.md").unlink()
        (self.root / "CHANGELOG.md").symlink_to(target)
        self.refused("CHANGELOG.md")
        self.assertEqual(target.read_text(), CHANGELOG)
        self.assertTrue((self.root / "CHANGELOG.md").is_symlink())
        self.assertIn("20.fixed.md", self.fragments())

    def test_check_does_not_refuse_symlinks(self) -> None:
        target = self.outside / "21.fixed.md"
        target.write_text("Fix (#21).\n")
        (self.root / "changelog.d" / "21.fixed.md").symlink_to(target)
        res = self.run_script("--check")
        self.assertEqual((res.returncode, res.stderr), (0, ""))


class SelfCheck(Case):
    """The post-render check in release(): calls to check_document/parse are counted in order."""

    def setUp(self) -> None:
        super().setUp()
        self.fragment("20.fixed.md", "Fix (#20).\n")
        self.before = self.text()

    def assert_refused(self) -> list[str]:
        with self.assertRaises(changelog_mod.ChangelogError) as ctx:
            changelog_mod.release(self.root, "0.3.0", "2026-03-01")
        self.assertIn("refusing to write an inconsistent", ctx.exception.problems[0])
        self.assertEqual(self.text(), self.before)
        self.assertIn("20.fixed.md", self.fragments())
        return list(ctx.exception.problems)

    def test_a_problem_from_check_document_on_the_rendered_text(self) -> None:
        real = changelog_mod.check_document
        calls = []

        def fake(doc: object) -> list[str]:
            calls.append(doc)
            return real(doc) if len(calls) < 2 else ["injected document problem"]

        with mock.patch.object(changelog_mod, "check_document", side_effect=fake):
            problems = self.assert_refused()
        self.assertEqual(len(calls), 2)
        self.assertIn("injected document problem", problems)

    def test_a_problem_from_parse_on_the_rendered_text(self) -> None:
        real = changelog_mod.parse
        calls = []

        def fake(text: str) -> tuple[object, list[str]]:
            calls.append(text)
            doc, problems = real(text)
            return (doc, problems) if len(calls) < 3 else (doc, ["injected parse problem"])

        with mock.patch.object(changelog_mod, "parse", side_effect=fake):
            problems = self.assert_refused()
        self.assertEqual(len(calls), 3)
        self.assertIn("injected parse problem", problems)

    def test_a_clean_render_is_written(self) -> None:
        changelog_mod.release(self.root, "0.3.0", "2026-03-01")
        self.assertIn("## [0.3.0] - 2026-03-01", self.text())
        self.assertEqual(self.fragments(), ["README.md"])


class Notes(Case):
    def test_prints_the_section_body(self) -> None:
        res = self.run_script("--notes", "0.2.0")
        self.assertEqual(res.returncode, 0)
        self.assertEqual(
            res.stdout,
            "### Security\n\n- Old security line (#3).\n\n### Added\n\n- Old added line (#2).\n",
        )

    def test_the_last_section_excludes_the_link_block(self) -> None:
        res = self.run_script("--notes", "0.1.0")
        self.assertEqual(res.stdout, "### Added\n\n- First (#1).\n")

    def test_missing_section(self) -> None:
        for version in ("9.9.9", "Unreleased"):
            with self.subTest(version=version):
                res = self.run_script("--notes", version)
                self.assertEqual((res.returncode, res.stdout), (1, ""))
                self.assertIn("no section", res.stderr)

    def test_empty_section(self) -> None:
        self.changelog(CHANGELOG.replace("### Added\n\n- First (#1).\n", ""))
        res = self.run_script("--notes", "0.1.0")
        self.assertEqual((res.returncode, res.stdout), (1, ""))
        self.assertIn("has no bullet", res.stderr)

    def test_a_section_of_only_headings(self) -> None:
        self.changelog(CHANGELOG.replace("- First (#1).\n", ""))
        res = self.run_script("--notes", "0.1.0")
        self.assertEqual((res.returncode, res.stdout), (1, ""))
        self.assertIn("has no bullet", res.stderr)

    def test_fragment_names_take_ascii_digits_only(self) -> None:
        self.fragment("\u0661\u0662.fixed.md", "Text (#1).\n")
        res = self.run_script("--check")
        self.assertEqual(res.returncode, 1)

    def test_the_repository_changelog_has_notes_for_0_1_4(self) -> None:
        res = self.run_script("--notes", "0.1.4", root=REPO)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertTrue(res.stdout.strip())
        self.assertNotIn("## [", res.stdout)


if __name__ == "__main__":
    unittest.main()
