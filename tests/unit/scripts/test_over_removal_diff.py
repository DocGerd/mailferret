"""scripts/over_removal_diff.py: the diff core, plus end-to-end runs on a throwaway git repo.

The end-to-end cases render real mail, so they run under pytest with the project's dependencies.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import os
import re
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from mailferret.content import hoisting
from tests.tooling.support import ENV, REPO, git

SCRIPT = REPO / "scripts" / "over_removal_diff.py"
FIXTURES = REPO / "tests" / "fixtures"
SNIPPETS = FIXTURES / "ordinary_snippets"
# Their text follows a hidden or coloured element with its own end tag: kept only where the
# source replay applies; on another libxml2 the tree-only reading hides it (fail closed).
REPLAY_ONLY = {"link_table.html", "preheader.html"}
REPLAYED = hoisting.etree.LIBXML_VERSION[:2] == hoisting.LIBXML2_MODELLED

spec = importlib.util.spec_from_file_location("over_removal_diff", SCRIPT)
assert spec and spec.loader
ord_diff = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ord_diff)


def ok(text: str) -> list[str]:
    return ["ok", text]


class Core(unittest.TestCase):
    def test_equal_is_silent(self) -> None:
        side = {"a": ok("one two"), "b": ["none"], "c": ["error", "ValueError"]}
        self.assertEqual(ord_diff.diff(side, dict(side)), [])

    def test_text_added_at_head_is_not_a_finding(self) -> None:
        self.assertEqual(ord_diff.diff({"a": ok("one two")}, {"a": ok("one zero two three")}), [])

    def test_removed_words_collapse_into_spans(self) -> None:
        base = {"a": ok("keep alpha beta keep gamma keep")}
        head = {"a": ok("keep keep keep")}
        self.assertEqual(ord_diff.diff(base, head), ["a:", '  - "alpha beta"', '  - "gamma"'])

    def test_whitespace_only_change_is_silent(self) -> None:
        self.assertEqual(ord_diff.diff({"a": ok("one\n\ntwo")}, {"a": ok("one two")}), [])

    def test_replaced_words_are_reported(self) -> None:
        self.assertEqual(
            ord_diff.diff({"a": ok("one two three")}, {"a": ok("one 2 three")}), ["a:", '  - "two"']
        )

    def test_failure_at_one_side_only_is_a_finding(self) -> None:
        base = {"a": ok("text"), "b": ok("text"), "c": ["error", "KeyError"], "d": ["none"]}
        head = {"a": ["error", "KeyError"], "b": ["none"], "c": ok("text"), "d": ok("text")}
        lines = ord_diff.diff(base, head)
        self.assertEqual([line.split(":")[0] for line in lines], ["a", "b", "c", "d"])

    def test_same_failure_class_at_both_sides_is_one_finding_only_if_it_is_an_error(self) -> None:
        self.assertEqual(ord_diff.diff({"a": ["none"]}, {"a": ["none"]}), [])
        self.assertEqual(
            ord_diff.diff({"a": ["error", "X"]}, {"a": ["error", "Y"]}),
            ["a: base error X; HEAD error Y"],
        )

    def test_one_sided_ok_payload_is_escaped_cut_and_single_line(self) -> None:
        evil = "a\x07\u202e\u200b\nb: only at base\n" + "y" * 300
        lines = ord_diff.diff({"a": ok(evil)}, {"a": ["none"]})
        self.assertEqual(len(lines), 1)
        line = lines[0]
        for raw in ("\x07", "\u202e", "\u200b", "\n"):
            self.assertNotIn(raw, line)
        for esc in ("\\u0007", "\\u202e", "\\u200b", "\\u000a"):
            self.assertIn(esc, line)
        self.assertTrue(line.startswith("a: base ok "))
        self.assertTrue(line.endswith('..."; HEAD none'))
        self.assertLess(len(line), 300)
        self.assertEqual(
            ord_diff.diff({"a": ["error", "KeyError"]}, {"a": ok("x")}),
            ['a: base error KeyError; HEAD ok "x"'],
        )

    def test_input_missing_at_one_side_is_a_finding(self) -> None:
        self.assertEqual(ord_diff.diff({"a": ok("x")}, {}), ["a: only at base"])
        self.assertEqual(ord_diff.diff({}, {"a": ok("x")}), ["a: only at HEAD"])

    def test_invisible_characters_are_escaped_and_long_spans_cut(self) -> None:
        line = ord_diff.diff({"a": ok("x​" + "y" * 300)}, {"a": ok("z")})[1]
        self.assertIn("\\u200b", line)
        self.assertNotIn("​", line)
        self.assertLess(len(line), 260)
        self.assertIn("...", line)


class Corpus(unittest.TestCase):
    def test_snippet_set(self) -> None:
        names = sorted(p.suffix for p in SNIPPETS.iterdir())
        self.assertIn(".html", names)
        self.assertIn(".txt", names)
        self.assertEqual(set(names), {".html", ".txt"})

    def test_head_against_head_is_silent(self) -> None:
        self.assertEqual(ord_diff.run_diff(REPO / "src", REPO / "src", FIXTURES), [])

    def test_ordinary_snippets_keep_all_their_words(self) -> None:
        shown = ord_diff._emit_side(REPO / "src", FIXTURES)
        for path in sorted(SNIPPETS.iterdir()):
            if path.name in REPLAY_ONLY and not REPLAYED:
                continue
            source = path.read_text(encoding="utf-8")
            if path.suffix == ".html":
                source = re.sub(r"(?s)<(style|title)\b.*?</\1>|<[^>]*>", " ", source)
            entry = shown[f"snippet/{path.name}"]
            self.assertEqual(entry[0], "ok", path.name)
            words = set(entry[1].split())
            for word in source.replace("&lt;", "<").replace("&gt;", ">").split():
                self.assertIn(word, words, f"{path.name}: {word}")


class EndToEnd(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="mf-over-removal-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = self.tmp / "repo"
        skip = shutil.ignore_patterns("__pycache__")
        shutil.copytree(REPO / "src" / "mailferret", self.repo / "src" / "mailferret", ignore=skip)
        for sub in ("eml", "ordinary_snippets"):
            shutil.copytree(FIXTURES / sub, self.repo / "tests" / "fixtures" / sub, ignore=skip)
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-q", "-m", "base")
        env = mock.patch.dict(os.environ, ENV, clear=True)
        env.start()
        self.addCleanup(env.stop)

    def run_main(self, ref: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = ord_diff.main([ref], repo=self.repo)
        return code, out.getvalue(), err.getvalue()

    def worktrees(self) -> list[str]:
        return git(self.repo, "worktree", "list").splitlines()[1:]

    def test_unchanged_tree_prints_nothing(self) -> None:
        self.assertEqual(self.run_main("HEAD"), (0, "", ""))
        self.assertEqual(self.worktrees(), [])

    def test_regression_that_hides_more_text_is_listed(self) -> None:
        cleaner = self.repo / "src" / "mailferret" / "content" / "invisible.py"
        source = cleaner.read_text(encoding="utf-8")
        needle = "spaced = text.translate(_CONTROLS)"
        self.assertIn(needle, source)
        cleaner.write_text(
            source.replace(needle, needle + '.replace("Thursday", "")'), encoding="utf-8"
        )
        code, out, err = self.run_main("HEAD")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("snippet/plain_reply.txt:", out)
        self.assertIn('"Thursday', out)
        self.assertEqual(self.worktrees(), [])

    def test_an_input_broken_only_at_head_is_listed(self) -> None:
        html = self.repo / "src" / "mailferret" / "content" / "html.py"
        html.write_text(
            html.read_text(encoding="utf-8")
            + "\n\ndef html_to_text(*a: object, **k: object) -> None:\n    raise RuntimeError\n",
            encoding="utf-8",
        )
        code, out, _ = self.run_main("HEAD")
        self.assertEqual(code, 0)
        self.assertIn("snippet/newsletter.html: base ok", out)

    def test_unknown_ref_fails_on_stderr(self) -> None:
        code, out, err = self.run_main("no-such-ref")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("no-such-ref", err)
        self.assertEqual(self.worktrees(), [])

    def test_option_like_ref_is_refused(self) -> None:
        self.assertEqual(self.run_main("--help")[0], 2)


if __name__ == "__main__":
    unittest.main()
