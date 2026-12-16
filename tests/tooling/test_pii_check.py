"""scripts/pii_check.py: one case per review finding. Run: python3 -m unittest discover -s tests/tooling -t ."""

from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import os
import re
import subprocess
import unittest
import zlib
from pathlib import Path
from unittest import mock

from .support import AT, EMAIL, ENV, HOME, SCANNER, RepoCase, git

spec = importlib.util.spec_from_file_location("pii_check", SCANNER)
assert spec and spec.loader
pii = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pii)


def hits(line: str, code: bool = False) -> set[str]:
    return set(pii.scan_line(line, [], code))


VALUE = "s3cr3t" + "Value9"


class Patterns(unittest.TestCase):
    def test_secret_assignments(self) -> None:
        for line in (
            "DB_PASS" + "WORD=" + f'"{VALUE}"',
            "imap_pass" + "word = " + f'"{VALUE}"',
            '"client_' + 'secret": ' + f'"{VALUE}"',
            "pass" + "word: " + VALUE,
            "api_" + "key: " + VALUE,
            "export imap_" + "pass=" + VALUE,
            "SMTP_PASS" + "WORD=" + VALUE,
            "token = " + f"'{VALUE}'",
        ):
            with self.subTest(line=line):
                self.assertIn("secret-assignment", hits(line))

    def test_placeholders_and_code_expressions_pass(self) -> None:
        for line, code in (
            ("pass" + "word: <your-password>", False),
            ("pass" + "word = ${IMAP_PASSWORD}", False),
            ('"pass' + 'word": "string"', False),
            ("secret_" + "name = " + f'"{VALUE}"', False),
            ("by" + "pass = " + VALUE, False),
            ("pass" + "word = getpass()", True),
            ("secret: " + "SecretStr = Field()", True),
            ("tok" + "en: ${{ secrets.GITHUB_TOKEN }}", False),
        ):
            with self.subTest(line=line):
                self.assertNotIn("secret-assignment", hits(line, code))

    def test_invisible_characters_do_not_hide_a_finding(self) -> None:
        for gap in ("\u200b", "\u00ad", "\ufeff", "\x00", "\x1b"):
            with self.subTest(gap=repr(gap)):
                self.assertIn("secret-assignment", hits("pass" + gap + "word: " + VALUE))
                self.assertIn("token", hits("github_" + "pat_" + "A1" * 15 + gap + "A1" * 15))
                self.assertIn("email-address", hits(EMAIL.replace("@", gap + "@")))
                self.assertIn("home-path", hits(HOME.replace("home", "ho" + gap + "me")))
        self.assertEqual(hits("tab\tseparated" + "\u200b" + " words"), set())

    def test_non_ascii_lines_are_stripped_too(self) -> None:
        self.assertIn("secret-assignment", hits("pass\x9dword: " + VALUE + " \u00e9"))
        self.assertEqual(pii.strip_invisible("a\tb\u00e9\x9d\u2028\u034fc"), "a\tb\u00e9c")

    def test_blank_and_default_ignorable_code_points_do_not_hide_a_finding(self) -> None:
        for gap in ("\u034f", "\ufe0f", "\U000e0100", "\u180b", "\u3164", "\u115f", "\uffa0", "\u2800", "\u2028"):
            with self.subTest(gap=hex(ord(gap))):
                self.assertIn("secret-assignment", hits("pass" + gap + "word: " + VALUE))
                self.assertIn("email-address", hits(EMAIL.replace("@", gap + "@")))

    def test_stripping_does_not_glue_a_word_onto_the_next_token(self) -> None:
        pat = "github_" + "pat_" + "A1" * 30
        for gap in ("\u200b", "\u00ad", "\ufeff", "\x01"):
            with self.subTest(gap=repr(gap)):
                self.assertIn("token", hits("x" + gap + pat))
                self.assertIn("token", hits("x" + gap + "AK" + "IA" + "A" * 16))
                self.assertIn("home-path", hits("abc" + gap + HOME + "/x"))

    def test_token_and_key_formats(self) -> None:
        self.assertIn("token", hits("github_" + "pat_" + "A1" * 30))
        self.assertIn("token", hits("key=AI" + "za" + "B" * 35))
        self.assertIn("private-key", hits("-----BEGIN " + "PGP PRIVATE KEY BLOCK-----"))
        self.assertIn("private-key", hits("PuTTY-User-" + "Key-File-3: ssh-ed25519"))

    def test_home_paths_without_trailing_separator(self) -> None:
        for line in (f"cd {HOME}", f'"{HOME}"', "C:\\" + "Users\\jroe", "/var" + HOME + "/x", "/mnt/c/" + "Users/jroe"):
            with self.subTest(line=line):
                self.assertIn("home-path", hits(line))

    def test_generic_accounts_and_noreply_pass(self) -> None:
        for line in ("/" + "home/ubuntu/x", "/" + "home/runner/work", "/" + "home/<user>/", "C:\\" + "Users\\Public",
                     "noreply" + AT + "github.com", "1+x" + AT + "users.noreply.github.com"):
            with self.subTest(line=line):
                self.assertEqual(hits(line), set())


class LocalPatterns(unittest.TestCase):
    def test_patterns_are_folded_once_per_run_and_still_match(self) -> None:
        local = ["acme  corp", "other\u00a0name"]
        pii._local_regexes.cache_clear()
        for _ in range(5):
            self.assertTrue(pii._local_hit("see acme corp here", local, []))
            self.assertTrue(pii._local_hit("see other  name", local, []))
            self.assertFalse(pii._local_hit("nothing here", local, []))
        info = pii._local_regexes.cache_info()
        self.assertEqual((info.misses, info.hits), (1, 14))


class Diffs(RepoCase):
    def test_plus_plus_line_is_content_not_header(self) -> None:
        self.write("notes.txt", f"a\n++ {EMAIL}\n++ b\n")
        git(self.repo, "add", "notes.txt")
        res = self.scan("--staged")
        self.assertEqual(res.returncode, 1)
        self.assertIn("notes.txt:2: email-address", res.stderr)
        self.assert_clean_output(res)

    def test_matching_file_name_is_redacted(self) -> None:
        self.write(f"{EMAIL}.txt", f"{EMAIL}\n")
        git(self.repo, "add", ".")
        res = self.scan("--staged")
        self.assertEqual(res.returncode, 1)
        self.assertIn("<path redacted #1>:0: email-address", res.stderr)
        self.assertIn("<path redacted #1>:1: email-address", res.stderr)
        self.assert_clean_output(res)

    def test_utf16_staged_and_full(self) -> None:
        self.write("u16.txt", ("hello\n" + EMAIL + "\n").encode("utf-16"))
        git(self.repo, "add", "u16.txt")
        self.assertEqual(self.scan("--staged").returncode, 1)
        git(self.repo, "commit", "-q", "-m", "u16")
        self.assertEqual(self.scan().returncode, 1)
        self.write("u16.txt", ("hello\n" + EMAIL + "\nmore\n" + HOME + "\n").encode("utf-16"))
        self.assertIn("home-path", self.scan("--unstaged").stderr)

    def test_nul_file_full_mode(self) -> None:
        stream = zlib.compress(f"BT ({HOME}/doc) Tj ET".encode())
        pdf = (b"%PDF-1.4\n\x00\x01\x02\n<< /Author (" + EMAIL.encode() + b") >>\nstream\n" + stream
               + b"\nendstream\n")
        self.write("fixture.pdf", pdf)
        git(self.repo, "add", "fixture.pdf")
        git(self.repo, "commit", "-q", "-m", "pdf")
        res = self.scan()
        self.assertEqual(res.returncode, 1)
        self.assertIn("fixture.pdf:0: email-address", res.stderr)
        self.assertIn("fixture.pdf:0: home-path", res.stderr)

    def test_force_added_ignored_file(self) -> None:
        self.write(".env", "IMAP_PASS" + "WORD=" + VALUE + "\n")
        self.assertEqual(self.scan("--include-untracked").returncode, 0)  # ignored: invisible without -f
        res = self.scan("--force-added", ".env")
        self.assertEqual(res.returncode, 1)
        self.assertIn(".env:1: secret-assignment", res.stderr)

    def test_message_file_scans_content_only(self) -> None:
        msg = self.write("q+" + HOME + "/COMMIT_EDITMSG", "fix: clean message\n", root=self.tmp)
        self.assertEqual(self.scan("--message-file", str(msg)).returncode, 0)
        msg.write_text(f"fix: mail {EMAIL}\n")
        res = self.scan("--message-file", str(msg))
        self.assertEqual(res.returncode, 1)
        self.assertIn("commit message #1:1: email-address", res.stderr)
        self.assert_clean_output(res)

    def test_commit_range_history_messages_identity(self) -> None:
        base = git(self.repo, "rev-parse", "HEAD").strip()
        self.write("a.txt", f"{EMAIL}\n")
        git(self.repo, "add", "a.txt")
        git(self.repo, "commit", "-q", "-m", "add")
        self.write("a.txt", "clean\n")
        git(self.repo, "commit", "-q", "-am", f"remove, see {HOME}")
        self.assertEqual(self.scan().returncode, 0)  # the final tree is clean
        res = self.scan("--commits", f"{base}..HEAD")
        self.assertEqual(res.returncode, 1)
        self.assertRegex(res.stderr, r"commit [0-9a-f]{12}:a.txt:1: email-address")
        self.assertRegex(res.stderr, r"commit [0-9a-f]{12} message:1: home-path")
        self.assertNotIn("author-email", res.stderr)
        self.assert_clean_output(res)

    def commit_message(self, message: str) -> str:
        base = git(self.repo, "rev-parse", "HEAD").strip()
        msg = self.write("MSG", message, root=self.tmp)
        git(self.repo, "commit", "-q", "--allow-empty", "-F", str(msg))
        return f"{base}..HEAD"

    def test_dependabot_signoff_exempt_in_commit_messages_only(self) -> None:
        signoff = pii.DEPENDABOT_SIGNOFF
        clean = self.scan("--commits", self.commit_message(f"bump x\n\n{signoff}\n"))
        self.assertEqual(clean.returncode, 0, clean.stderr)
        res = self.scan("--commits", self.commit_message(f"bump y\n\n{signoff}\nsee {HOME}\n{signoff}\n"))
        self.assertEqual(res.returncode, 1)
        self.assertRegex(res.stderr, r"message:4: home-path")
        self.assertNotIn("email-address", res.stderr)
        self.assert_clean_output(res)

    def test_dependabot_signoff_lookalikes_fail(self) -> None:
        signoff = pii.DEPENDABOT_SIGNOFF
        address = signoff[signoff.index("<") + 1 : -1]
        for line in (
            f"Co-authored-by: x <{address}>",
            address,
            signoff + " extra",
            signoff.replace("dependabot[bot]", "someone"),
            signoff.replace("Signed-off-by", "signed-off-by"),
            " " + signoff,
            signoff + "\u200b",
        ):
            with self.subTest(line=line):
                rng = self.commit_message(f"bump\n\n{line}\n")
                res = self.scan("--commits", rng)
                self.assertEqual(res.returncode, 1)
                self.assertIn("message:3: email-address", res.stderr)

    def test_dependabot_signoff_in_file_fails(self) -> None:
        self.write("a.txt", pii.DEPENDABOT_SIGNOFF + "\n")
        git(self.repo, "add", "a.txt")
        git(self.repo, "commit", "-q", "-m", "add")
        res = self.scan("--commits", "HEAD~1..HEAD")
        self.assertEqual(res.returncode, 1)
        self.assertRegex(res.stderr, r"commit [0-9a-f]{12}:a.txt:1: email-address")

    def test_dependabot_signoff_in_message_file_fails(self) -> None:
        msg = self.write("MSG", f"bump\n\n{pii.DEPENDABOT_SIGNOFF}\n", root=self.tmp)
        res = self.scan("--message-file", str(msg))
        self.assertEqual(res.returncode, 1)
        self.assertIn("commit message #1:3: email-address", res.stderr)

    def test_commit_range_scans_merge_commits(self) -> None:
        base = git(self.repo, "rev-parse", "HEAD").strip()
        git(self.repo, "switch", "-q", "-c", "side")
        self.write("side.txt", "clean\n")
        git(self.repo, "add", "side.txt")
        git(self.repo, "commit", "-q", "-m", "side")
        git(self.repo, "switch", "-q", "main")
        git(self.repo, "merge", "-q", "--no-ff", "--no-commit", "side")
        self.write("evil.txt", f"{EMAIL}\n")  # content only the merge commit introduces
        git(self.repo, "add", "evil.txt")
        git(self.repo, "commit", "-q", "-m", "merge side")
        merge = git(self.repo, "rev-parse", "HEAD").strip()
        res = self.scan("--commits", f"{base}..HEAD")
        self.assertIn(f"commit {merge[:12]}:evil.txt:1: email-address", res.stderr)
        self.assertNotIn("side.txt", res.stderr)
        self.assert_clean_output(res)

    def test_commit_range_flags_non_noreply_author(self) -> None:
        base = git(self.repo, "rev-parse", "HEAD").strip()
        git(self.repo, "commit", "-q", "--allow-empty", "-m", "x", "--author", f"Jane <{EMAIL}>")
        res = self.scan("--commits", f"{base}..HEAD")
        self.assertIn("author-email", res.stderr)
        self.assertNotIn("committer-email", res.stderr)
        self.assert_clean_output(res)


class Subdir(RepoCase):
    """Run from a subdirectory, every mode sees the whole repo and reports repo-relative paths."""

    def setUp(self) -> None:
        super().setUp()
        self.sub = self.repo / "sub"
        self.sub.mkdir()

    def plant(self) -> None:
        self.write("other/z.txt", f"{HOME}\n")
        self.write("sub/y.txt", f"{EMAIL}\n")

    def assert_found(self, res: subprocess.CompletedProcess[str]) -> None:
        self.assertEqual(res.returncode, 1, res.stderr)
        self.assertIn("other/z.txt:1: home-path", res.stderr)
        self.assertIn("sub/y.txt:1: email-address", res.stderr)
        self.assert_clean_output(res)

    def test_staged(self) -> None:
        self.plant()
        git(self.repo, "add", ".")
        self.assert_found(self.scan("--staged", cwd=self.sub))

    def test_unstaged(self) -> None:
        self.write("other/z.txt", "clean\n")
        self.write("sub/y.txt", "clean\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-q", "-m", "files")
        self.plant()
        self.assert_found(self.scan("--unstaged", cwd=self.sub))

    def test_full_tree(self) -> None:
        self.plant()
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-q", "-m", "files")
        self.assert_found(self.scan(cwd=self.sub))

    def test_include_untracked(self) -> None:
        self.plant()
        self.assert_found(self.scan("--include-untracked", cwd=self.sub))

    def test_force_added_spec_is_working_directory_relative(self) -> None:
        self.write(".env", f"{HOME}\n")
        self.write("sub/.env", f"{EMAIL}\n")
        git(self.repo, "check-ignore", "-q", "sub/.env")
        res = self.scan("--force-added", ".env", cwd=self.sub)
        self.assertEqual(res.returncode, 1, res.stderr)
        self.assertIn("sub/.env:1: email-address", res.stderr)
        self.assertNotIn("home-path", res.stderr)
        res = self.scan("--force-added", "../.env", cwd=self.sub)
        self.assertIn(".env:1: home-path", res.stderr)
        self.assertNotIn("email-address", res.stderr)

    def test_commits(self) -> None:
        base = git(self.repo, "rev-parse", "HEAD").strip()
        self.plant()
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-q", "-m", "files")
        res = self.scan("--commits", f"{base}..HEAD", cwd=self.sub)
        self.assertRegex(res.stderr, r"commit [0-9a-f]{12}:other/z.txt:1: home-path")
        self.assertRegex(res.stderr, r"commit [0-9a-f]{12}:sub/y.txt:1: email-address")

    def test_explicit_paths_are_reported_repo_relative(self) -> None:
        self.plant()
        res = self.scan("y.txt", "../other/z.txt", cwd=self.sub)
        self.assert_found(res)

    def test_message_file_is_working_directory_relative(self) -> None:
        self.write("sub/msg.txt", f"fix: {EMAIL}\n")
        res = self.scan("--message-file", "msg.txt", cwd=self.sub)
        self.assertIn("commit message #1:1: email-address", res.stderr)

    def test_local_patterns_are_read_from_a_subdirectory(self) -> None:
        self.write(git(self.repo, "rev-parse", "--git-path", "info/pii-patterns").strip(), "zzlocal\n")
        self.write("other/z.txt", "ZZLocal\n")
        git(self.repo, "add", ".")
        self.assertIn("other/z.txt:1: local-pattern", self.scan("--staged", cwd=self.sub).stderr)

    def test_missing_or_directory_path_fails_closed(self) -> None:
        self.write("sub/y.txt", "clean\n")
        for given in ("nope.txt", "sub", "."):
            with self.subTest(path=given):
                self.assertEqual(self.scan(given).returncode, 3)
        self.assertEqual(self.scan("sub/y.txt", "nope.txt").returncode, 3)

    def test_symlinked_directory_path(self) -> None:
        self.write("sub/y.txt", "clean\n")
        try:
            (self.repo / "ld").symlink_to("sub", target_is_directory=True)
        except OSError:
            self.skipTest("symlinks unsupported")
        for given in ("ld/", "ld/.", "./ld/.", "sub/../ld/.", f"{self.repo}/ld/.", "sub/", "."):
            with self.subTest(path=given):
                self.assertEqual(self.scan(given).returncode, 3)
        self.assertEqual(self.scan("ld").returncode, 0)  # a link is scanned as its target string

    def test_symlinks_with_trailing_separator_and_untraversable_directory(self) -> None:
        self.write("f.txt", "clean\n")
        try:
            (self.repo / "dl").symlink_to("missing")
            (self.repo / "lf").symlink_to("f.txt")
        except OSError:
            self.skipTest("symlinks unsupported")
        for given in ("dl/", "lf/"):
            with self.subTest(path=given):
                self.assertEqual(self.scan(given).returncode, 3)
        for given in ("dl", "lf"):
            with self.subTest(path=given):
                self.assertEqual(self.scan(given).returncode, 0)

    @unittest.skipIf(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0), "needs permission checks")
    def test_untraversable_directory_behind_a_symlink(self) -> None:
        locked = self.write("locked/x", "clean\n").parent
        try:
            (self.repo / "lk").symlink_to("locked", target_is_directory=True)
        except OSError:
            self.skipTest("symlinks unsupported")
        locked.chmod(0)
        self.addCleanup(locked.chmod, 0o700)
        self.assertEqual(self.scan("lk/.").returncode, 3)
        self.assertEqual(self.scan("lk").returncode, 0)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "needs FIFOs")
    def test_special_file_path_fails_closed_without_blocking(self) -> None:
        os.mkfifo(self.repo / "pipe")
        for args in (["pipe"], ["--message-file", "pipe"]):
            with self.subTest(args=args):
                res = subprocess.run(["python3", str(SCANNER), *args], cwd=self.repo, env=ENV, capture_output=True,
                                     text=True, timeout=20)
                self.assertEqual(res.returncode, 3)

    def test_literal_pathspecs_for_odd_file_names(self) -> None:
        base = git(self.repo, "rev-parse", "HEAD").strip()
        names = [":x", "*.txt", ":(exclude)y", "[a].txt"]
        for name in names:
            self.write(name, f"{EMAIL}\n")
        git(self.repo, "--literal-pathspecs", "add", "--", *names)
        res = self.scan("--staged")
        self.assertEqual(res.returncode, 1, res.stderr)
        for name in names:
            self.assertIn(f"{name}:1: email-address", res.stderr)
        git(self.repo, "commit", "-q", "-m", "odd names")
        res = self.scan("--commits", f"{base}..HEAD")
        for name in names:
            self.assertRegex(res.stderr, rf"commit [0-9a-f]{{12}}:{re.escape(name)}:1: email-address")
        for name in names:
            self.write(name, f"{HOME}\n")
        res = self.scan("--unstaged")
        for name in names:
            self.assertIn(f"{name}:1: home-path", res.stderr)

    def test_outside_a_repository_fails_closed(self) -> None:
        outside = self.tmp / "outside"
        outside.mkdir()
        self.write("f.txt", "clean\n", root=outside)
        self.assertEqual(self.scan("f.txt", cwd=outside).returncode, 3)


BRAND = "exam" + "plesoft"
NEAR = "oth" + "ersoft"
COPY = "\u00a9 2026 Jane" + " Roe"
SIGN = "\u00a9 2026 Jane" + " Doe"
OK = "docs/brand/a.svg"
TABLES = {
    "TOKEN_KINDS": {
        "brand": (pii.TOKEN_KINDS["brand"][0], frozenset({pii.digest(BRAND)})),
        "copyright": (pii.TOKEN_KINDS["copyright"][0], frozenset({pii.digest(COPY)})),
    },
    "PATH_RULES": {
        OK: (frozenset({"brand"}), None, None),
        "docs/brand/r.md": (frozenset({"brand", "copyright"}), None, None),
        "README.md": (
            frozenset({"brand"}),
            re.compile(pii.PATH_RULES["README.md"][1].pattern.replace(re.escape(pii._BANNER_SRC), re.escape(OK))),
            1,
        ),
    },
}


class Digests(unittest.TestCase):
    def test_normalisation_and_shipped_table(self) -> None:
        self.assertEqual(pii.digest("  Foo \t BAR\n"), hashlib.sha256(b"foo bar").hexdigest())
        self.assertEqual(
            set(pii.PATH_RULES),
            {"docs/brand/banner.svg", "docs/brand/social-card.svg", "README.md", "docs/brand/identity-rationale.md"},
        )
        kinds, scope, only_line = pii.PATH_RULES["README.md"]
        self.assertEqual((kinds, only_line), ({"brand"}, 1))
        assert scope is not None
        url = "https://raw.githubusercontent.com/DocGerd/mailferret/main/docs/brand/banner.svg"
        for ok in (
            f'<img src="{url}" alt="x">',
            f"<img alt='x' src = '{url}' width=\"100%\" />  ",
            f'<img\tsrc="{url}">',
            f'<img src="{url}" alt="x" width="100%" height=9>',
        ):
            self.assertTrue(scope.search(ok), ok)
        for bad in (
            f'<img data-src="x" src="{url}">',
            f'<img src="{url}" srcsetx="y">',
            f'<img src="{url}" data-srcset="z">',
            f'<img src="{url}" onerror="x">',
            f'<img src="{url}" class="x">',
            f'<img src="{url}" style="x" alt="y">',
            f'<!-- {url} --> <img src="other.svg">',
            f'<img data-src="{url}">',
            f'<img alt="x src=\'{url}\'">',
            f'`<img src="{url}">`',
            f'<!-- <img src="{url}"> -->',
            f' <img src="{url}">',
            f'<img src="{url}"> trailing',
            f'<img src="{url}"><!--',
            f'<img src="{url}.png">',
            f'<IMG src="{url}">',
            '<img src="docs/brand/banner.svg">',
            f'<img src="{url.replace("https", "http")}">',
            f'<img src="{url.replace("raw.githubusercontent.com", "example.com")}">',
            f'<img src="{url.replace("DocGerd/mailferret", "other/mailferret")}">',
            f'<img src="{url.replace("DocGerd/mailferret", "DocGerd/other")}">',
            f'<img src="{url.replace("/main/", "/dev/")}">',
            f'<img src="{url.replace("banner", "social-card")}">',
            f'<img src="{url}?x=1">',
            f'<img src="{url}" src="other.svg">',
            f'<img src="other.svg" src="{url}">',
            f'<img src="{url}" SRC="other.svg">',
            f'<img src="{url}" src>',
            f'<img src="{url}" src=other.svg>',
            f'<img src="{url}" srcset="other.svg 2x">',
            f'<img srcset="other.svg 2x" src="{url}">',
            f"<img src='{url}' SrcSet='other.svg'>",
            f'<img src="{url}" srcset>',
            f'<img src="x{url}">',
        ):
            self.assertFalse(scope.search(bad), bad)
        self.assertEqual(pii.PATH_RULES["docs/brand/identity-rationale.md"][0], {"brand", "copyright"})
        self.assertEqual({k: len(v[1]) for k, v in pii.TOKEN_KINDS.items()}, {"brand": 1, "copyright": 1})

    def test_no_rule_leaves_scan_line_unchanged(self) -> None:
        line = f"see {EMAIL}"
        self.assertEqual(list(pii.scan_line(line, [])), list(pii.scan_line(line, [], False, "x.md")))
        with mock.patch.multiple(pii, **TABLES):
            self.assertEqual(pii.excused_spans("x.md", BRAND), [])
            self.assertEqual(pii.excused_spans(None, BRAND), [])
            self.assertEqual(pii.excused_spans(OK, BRAND), [(0, len(BRAND))])

    def test_scoped_rule_applies_to_its_line_only(self) -> None:
        tag = f'<img src="{OK}" alt="{BRAND}">'
        with mock.patch.multiple(pii, **TABLES):
            self.assertEqual(len(pii.excused_spans("README.md", tag, 1)), 1)
            for no in (None, 0, 2):
                self.assertEqual(pii.excused_spans("README.md", tag, no), [])


class Allow(RepoCase):
    """Synthetic tokens and tables; the scanner runs in-process so the tables can be patched."""

    def setUp(self) -> None:
        super().setUp()
        patterns = git(self.repo, "rev-parse", "--git-path", "info/pii-patterns").strip()
        self.write(patterns, f"{BRAND}\n{NEAR}\nJane Roe\nJane Doe\nJane Roe Smith\nother-word\n"
            f"{BRAND} gmbh\n{BRAND}-labs\nmail.{BRAND}.de\nroe, springfield\n", root=self.repo)

    def run_scan(self, *args: str, cwd: Path | None = None) -> tuple[int, str]:
        err = io.StringIO()
        with (
            mock.patch.dict(os.environ, ENV, clear=True),
            contextlib.chdir(cwd or self.repo),
            mock.patch.multiple(pii, **TABLES),
            contextlib.redirect_stderr(err),
        ):
            code = pii.main(list(args))
        return code, err.getvalue()

    def commit(self, rel: str, content: str) -> None:
        self.write(rel, content)
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", f"add {rel}")

    def test_allowed_in_full_tree_staged_and_commits(self) -> None:
        base = git(self.repo, "rev-parse", "HEAD").strip()
        self.write(OK, f"<title>{BRAND}</title>\n")
        self.write("docs/brand/r.md", f"{COPY}. Made by {BRAND}.\n".encode())
        git(self.repo, "add", "-A")
        self.assertEqual(self.run_scan("--staged"), (0, ""))
        git(self.repo, "commit", "-q", "-m", "brand files")
        self.assertEqual(self.run_scan(), (0, ""))
        self.assertEqual(self.run_scan("--commits", f"{base}..HEAD"), (0, ""))
        self.assertEqual(self.run_scan(OK, "docs/brand/r.md"), (0, ""))

    def test_allowed_in_untracked_and_force_added(self) -> None:
        self.write(OK, f"{BRAND}\n")
        self.assertEqual(self.run_scan("--include-untracked"), (0, ""))
        self.assertEqual(self.run_scan("--force-added", "docs"), (0, ""))

    def test_allow_is_the_same_from_a_subdirectory(self) -> None:
        sub = self.repo / "docs"
        self.write(OK, f"{BRAND}\n")
        self.write("docs/other.svg", f"{BRAND}\n")
        for mode in (["--include-untracked"], ["--force-added", "."]):
            with self.subTest(mode=mode):
                code, err = self.run_scan(*mode, cwd=sub)
                self.assertEqual(code, 1)
                self.assertIn("docs/other.svg:1: local-pattern", err)
                self.assertNotIn(f"{OK}:", err)
        git(self.repo, "add", "-A")
        for mode in (["--staged"], []):
            with self.subTest(mode=mode):
                self.assertEqual(self.run_scan(*mode, cwd=sub), self.run_scan(*mode))
        self.assertIn("docs/other.svg:1: local-pattern", self.run_scan("--staged", cwd=sub)[1])
        self.assertNotIn(f"{OK}:", self.run_scan("--staged", cwd=sub)[1])
        git(self.repo, "commit", "-q", "-m", "docs")
        self.write(OK, f"{BRAND}\n{BRAND} other-word\n")
        self.assertEqual(self.run_scan("--unstaged", cwd=sub), self.run_scan("--unstaged"))
        self.assertIn(f"{OK}:2: local-pattern", self.run_scan("--unstaged", cwd=sub)[1])
        self.assertNotIn(f"{OK}:1:", self.run_scan("--unstaged", cwd=sub)[1])

    def test_explicit_path_rule_needs_the_plain_repo_relative_name(self) -> None:
        self.write(OK, f"{BRAND}\n")
        self.assertEqual(self.run_scan(OK), (0, ""))
        self.assertEqual(self.run_scan("brand/a.svg", cwd=self.repo / "docs"), (0, ""))
        for given in ("../docs/brand/a.svg", "./brand/a.svg"):
            with self.subTest(path=given):
                self.assertEqual(self.run_scan(given, cwd=self.repo / "docs")[0], 1)

    def test_same_token_elsewhere_is_flagged(self) -> None:
        base = git(self.repo, "rev-parse", "HEAD").strip()
        self.write("docs/other.svg", f"{BRAND}\n")
        git(self.repo, "add", "-A")
        self.assertIn("docs/other.svg:1: local-pattern", self.run_scan("--staged")[1])
        git(self.repo, "commit", "-q", "-m", "other")
        self.assertIn("docs/other.svg:1: local-pattern", self.run_scan()[1])
        self.assertIn(":docs/other.svg:1: local-pattern", self.run_scan("--commits", f"{base}..HEAD")[1])

    def test_other_pattern_or_secret_on_the_same_line_is_flagged(self) -> None:
        self.write(OK, f"{BRAND} other-word\n{BRAND} {EMAIL}\n{BRAND}\n")
        code, err = self.run_scan(OK)
        self.assertEqual(code, 1)
        self.assertIn(f"{OK}:1: local-pattern", err)
        self.assertIn(f"{OK}:2: email-address", err)
        self.assertNotIn(f"{OK}:3:", err)

    def test_token_inside_a_larger_match_does_not_hide_it(self) -> None:
        self.write(OK, f"x{AT}{BRAND}.de\n{BRAND}{AT}realhost.de\n{HOME[:-4]}{BRAND}\n")
        code, err = self.run_scan(OK)
        self.assertEqual(code, 1)
        self.assertIn(f"{OK}:1: email-address", err)
        self.assertIn(f"{OK}:2: email-address", err)
        self.assertIn(f"{OK}:3: home-path", err)

    def test_pattern_extending_past_the_token_is_flagged(self) -> None:
        self.write(OK, f"{BRAND} gmbh\n{BRAND}-labs\nmail.{BRAND}.de\n{BRAND} fine\n")
        code, err = self.run_scan(OK)
        self.assertEqual(code, 1)
        for no in (1, 2, 3):
            self.assertIn(f"{OK}:{no}: local-pattern", err)
        self.assertNotIn(f"{OK}:4:", err)

    def test_whitespace_variants_of_a_spaced_pattern_are_flagged(self) -> None:
        for gap in ("  ", "\t", "\u00a0"):
            with self.subTest(gap=repr(gap)):
                self.write(OK, f"{BRAND}{gap}gmbh\n")
                self.assertIn(f"{OK}:1: local-pattern", self.run_scan(OK)[1])
                self.write("docs/brand/r.md", f"{COPY.replace(' ', gap)}{gap}smith\n".encode())
                self.assertIn("docs/brand/r.md:1: local-pattern", self.run_scan("docs/brand/r.md")[1])

    def test_overlapping_occurrence_outside_a_span_is_found(self) -> None:
        self.write(OK, f"{BRAND} gmbh {BRAND}\n")
        self.assertIn(f"{OK}:1: local-pattern", self.run_scan(OK)[1])

    def test_copyright_pattern_extending_past_the_token_is_flagged(self) -> None:
        self.write("docs/brand/r.md", f"{COPY}-Smith\n{COPY}, Springfield\n{COPY}\n".encode())
        code, err = self.run_scan("docs/brand/r.md")
        self.assertEqual(code, 1)
        self.assertIn("docs/brand/r.md:1: local-pattern", err)
        self.assertIn("docs/brand/r.md:2: local-pattern", err)
        self.assertNotIn("docs/brand/r.md:3:", err)

    def test_one_occurrence_inside_and_one_outside_is_flagged(self) -> None:
        self.write(OK, f"{BRAND} x{BRAND}\n{BRAND} {BRAND}\n")
        code, err = self.run_scan(OK)
        self.assertEqual(code, 1)
        self.assertIn(f"{OK}:1: local-pattern", err)
        self.assertNotIn(f"{OK}:2:", err)

    def test_required_scope_rule(self) -> None:
        tag = f'<img src="{OK}" alt="{BRAND}">'
        self.write(
            "README.md",
            f"{tag}\n{tag} {BRAND}\n<!-- {OK} --> {BRAND}\n![{BRAND}]({OK})\nplain {BRAND} line\n",
        )
        code, err = self.run_scan("README.md")
        self.assertEqual(code, 1)
        self.assertNotIn("README.md:1:", err)
        for no in (2, 3, 4, 5):
            self.assertIn(f"README.md:{no}: local-pattern", err)

    def test_banner_tag_is_excused_only_as_a_real_whole_line_element(self) -> None:
        tag = f'<img src="{OK}" alt="{BRAND}">'
        for first in (
            f"`{tag}`",
            f"<!-- {tag} -->",
            f"{tag}<!--",
            f"{tag} {tag}",
            f'<img data-src="{OK}" alt="{BRAND}">',
            f'<img alt="x src=\'{OK}\' {BRAND}">',
        ):
            with self.subTest(first=first):
                self.write("README.md", f"{first}\n")
                self.assertIn("README.md:1: local-pattern", self.run_scan("README.md")[1])
        self.write("README.md", f"<!--\n{tag}\n-->\n```\n{tag}\n```\n")
        code, err = self.run_scan("README.md")
        self.assertEqual(code, 1)
        self.assertIn("README.md:2: local-pattern", err)
        self.assertIn("README.md:5: local-pattern", err)
        self.write("README.md", f"x\n{tag}\n")
        self.assertIn("README.md:2: local-pattern", self.run_scan("README.md")[1])

    def test_banner_tag_with_lookalike_or_blank_separators_is_not_excused(self) -> None:
        for first in (
            f'<img` src="{OK}" alt="{BRAND}">',
            f'<img src="{OK}" `{BRAND}`>',
            f'<img\u200b src="{OK}" alt="{BRAND}">',
            f'<img\u00a0src="{OK}" alt="{BRAND}">',
            f'<img src="{OK}"\u00a0alt="{BRAND}">',
            f'\ufeff\ufeff<img src="{OK}" alt="{BRAND}">',
            f'<img src="{OK}" alt="{BRAND}" alt="x">',
            f'<img src="{OK}" ALT="x" alt="{BRAND}">',
            f'<img src="{OK}" alt="{BRAND}" onload="x">',
            f'<img\u200b src="{OK}" alt="{BRAND[:4]}\u200b{BRAND[4:]}">',
        ):
            with self.subTest(first=first):
                self.write("README.md", f"{first}\n")
                self.assertIn("README.md:1: local-pattern", self.run_scan("README.md")[1])

    def test_a_leading_byte_order_mark_keeps_the_banner_excuse_on_line_one_only(self) -> None:
        tag = f'<img src="{OK}" alt="{BRAND}">'
        self.write("README.md", f"\ufeff{tag}\n".encode())
        self.assertEqual(self.run_scan("README.md"), (0, ""))
        self.write("README.md", f"x\n\ufeff{tag}\n".encode())
        self.assertIn("README.md:2: local-pattern", self.run_scan("README.md")[1])

    def test_unicode_space_separators_do_not_split_a_multi_word_local_pattern(self) -> None:
        for space in ("\u00a0", "\u2003", "\u3000", "\u202f", " ", "\t", "  ", "\u2028", "\x85", " \u200b "):
            with self.subTest(space=space):
                found = list(pii.scan_line(f"x foo{space}bar y", ["foo bar"]))
                self.assertIn("local-pattern", found)
        self.assertNotIn("local-pattern", list(pii.scan_line("x foobar y", ["foo bar"])))

    def test_cr_only_line_endings_do_not_hide_a_fence_inside_an_attribute(self) -> None:
        self.write("README.md", f'<img src="{OK}" alt="x\r```\r{BRAND}\r```\r">\r'.encode())
        self.assertIn("README.md:1: local-pattern", self.run_scan("README.md")[1])

    def test_crlf_files_patches_and_messages_are_scanned_without_the_carriage_return(self) -> None:
        base = git(self.repo, "rev-parse", "HEAD").strip()
        tag = f'<img src="{OK}" alt="{BRAND}">'
        self.write("README.md", f"{tag}\r\nx\r\n".encode())
        git(self.repo, "add", "-A")
        self.assertEqual(self.run_scan("--staged"), (0, ""))
        git(self.repo, "commit", "-q", "-m", "feat: crlf\r\n\r\nbody")
        self.assertEqual(self.run_scan("--commits", f"{base}..HEAD"), (0, ""))
        msg = self.write("msg.txt", f"one\r\n{BRAND[:4]}\x0b{BRAND[4:]}\r\n", root=self.tmp)
        self.assertIn("commit message #1:2: local-pattern", self.run_scan("--message-file", str(msg))[1])
        git(self.repo, "commit", "-q", "--allow-empty", "-m", f"feat: {BRAND[:4]}\x0b{BRAND[4:]}")
        self.assertIn(" message:1: local-pattern", self.run_scan("--commits", f"{base}..HEAD")[1])

    def test_local_patterns_file_separated_by_any_line_break(self) -> None:
        patterns = git(self.repo, "rev-parse", "--git-path", "info/pii-patterns").strip()
        self.write(patterns, "first-word\rsecond-word\x0bthird-word\u2028fourth-word\n", root=self.repo)
        for word in ("first-word", "second-word", "third-word", "fourth-word"):
            with self.subTest(word=word):
                self.write("docs/other.md", f"see {word}\n")
                self.assertEqual(self.run_scan("docs/other.md")[0], 1)

    def test_banner_tag_with_crlf_line_ending_is_excused(self) -> None:
        self.write("README.md", f'<img src="{OK}" alt="{BRAND}">\r\nx\r\n'.encode())
        self.assertEqual(self.run_scan("README.md"), (0, ""))

    def test_utf16_banner_in_a_patch_is_not_excused_by_a_renumbered_line(self) -> None:
        self.write("README.md", "a\nb\nc\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "readme")
        tag = f'<img src="{OK}" alt="{BRAND}">'
        self.write("README.md", b"a\nb\nc\n" + b"\xff\xfe" + (tag + "\n").encode("utf-16-le"))
        git(self.repo, "add", "-A")
        self.assertEqual(self.run_scan("--staged")[0], 1)

    def test_banner_tag_is_excused_in_every_mode(self) -> None:
        base = git(self.repo, "rev-parse", "HEAD").strip()
        self.write("README.md", f'<img src="{OK}" alt="{BRAND}">\n')
        self.assertEqual(self.run_scan("--unstaged"), (0, ""))
        git(self.repo, "add", "-A")
        self.assertEqual(self.run_scan("--staged"), (0, ""))
        git(self.repo, "commit", "-q", "-m", "banner")
        self.assertEqual(self.run_scan("--commits", f"{base}..HEAD"), (0, ""))
        self.assertEqual(self.run_scan(), (0, ""))

    def test_invisible_characters_cannot_split_a_token_or_a_pattern(self) -> None:
        for gap in ("\u200b", "\u00ad", "\ufeff", "\u2060", "\u200d", "\x01", "\x7f", "\x00"):
            with self.subTest(gap=repr(gap)):
                self.write(OK, f"{BRAND}{gap} gmbh\n{BRAND}{gap}-labs\n{BRAND[:4]}{gap}{BRAND[4:]}{gap}gmbh\n")
                code, err = self.run_scan(OK)
                self.assertEqual(code, 1)
                if gap == "\x00":  # a NUL makes the file binary: strings are reported on line 0
                    self.assertIn(f"{OK}:0: local-pattern", err)
                else:
                    for no in (1, 2, 3):
                        self.assertIn(f"{OK}:{no}: local-pattern", err)
                self.write("docs/brand/other.svg", f"{BRAND[:4]}{gap}{BRAND[4:]}\n")
                self.assertRegex(self.run_scan("docs/brand/other.svg")[1], r"docs/brand/other\.svg:[01]: local-pattern")

    def test_blank_code_points_and_line_separators_cannot_split_a_pattern(self) -> None:
        for gap in ("\u034f", "\ufe0f", "\u3164", "\x0b", "\x0c", "\x1c", "\x85", "\u2028", "\r"):
            with self.subTest(gap=repr(gap)):
                self.write("docs/other.md", f"{BRAND[:4]}{gap}{BRAND[4:]}\n")
                self.assertIn("docs/other.md:1: local-pattern", self.run_scan("docs/other.md")[1])
                self.assertIn("docs/other.md:1: local-pattern", self.run_scan("--include-untracked")[1])
                msg = self.write("msg.txt", f"{BRAND[:4]}{gap}{BRAND[4:]}\n", root=self.tmp)
                self.assertIn(": local-pattern", self.run_scan("--message-file", str(msg))[1])

    def test_a_gap_before_a_suffix_does_not_extend_the_token(self) -> None:
        self.write(OK, f"{BRAND}\u034fs\n")
        self.assertIn(f"{OK}:1: local-pattern", self.run_scan(OK)[1])

    def test_nul_files_are_scanned_with_invisible_characters_removed(self) -> None:
        for gap in ("\u200b", "\x01", "\x1b", "\x7f"):
            with self.subTest(gap=repr(gap)):
                self.write("docs/other.bin", f"{BRAND[:4]}{gap}{BRAND[4:]}\nfoo\0bar\n".encode())
                self.assertIn("docs/other.bin:0: local-pattern", self.run_scan("docs/other.bin")[1])

    def test_local_patterns_with_a_bom_before_a_comment_stay_comments(self) -> None:
        patterns = git(self.repo, "rev-parse", "--git-path", "info/pii-patterns").strip()
        self.write(patterns, "\ufeff# comment-word\nreal-pattern\n", root=self.repo)
        self.write("docs/other.md", "# comment-word\n")
        self.assertEqual(self.run_scan("docs/other.md"), (0, ""))
        self.write("docs/other.md", "a real-pattern here\n")
        self.assertEqual(self.run_scan("docs/other.md")[0], 1)

    def test_invisible_characters_inside_a_local_pattern_still_match(self) -> None:
        patterns = git(self.repo, "rev-parse", "--git-path", "info/pii-patterns").strip()
        self.write(patterns, f"inv\u200bisible-word\n", root=self.repo)
        self.write("docs/other.md", "see invisible-word here\n")
        self.assertIn("docs/other.md:1: local-pattern", self.run_scan("docs/other.md")[1])

    def test_token_stays_excused_when_invisible_characters_are_stripped_from_the_line(self) -> None:
        self.write(OK, f"\ufeff{BRAND}\u200b\n")
        self.assertEqual(self.run_scan(OK), (0, ""))

    def test_wrong_kind_is_not_excused(self) -> None:
        self.write(OK, f"{COPY}\n".encode())
        self.assertIn(f"{OK}:1: local-pattern", self.run_scan(OK)[1])
        self.write("docs/brand/r.md", f"{BRAND} {SIGN}\n".encode())
        self.assertIn("docs/brand/r.md:1: local-pattern", self.run_scan("docs/brand/r.md")[1])

    def test_non_exact_paths_get_no_allow(self) -> None:
        path = self.write(OK, f"{BRAND}\n")
        for given in (f"./{OK}", str(path), "docs/brand/../brand/a.svg"):
            with self.subTest(path=given):
                self.assertEqual(self.run_scan(given)[0], 1)

    def test_path_through_a_symlinked_directory_gets_no_allow(self) -> None:
        other = self.tmp / "elsewhere"
        self.write("a.svg", f"{BRAND}\n", root=other)
        (self.repo / "docs").mkdir()
        try:
            (self.repo / "docs" / "brand").symlink_to(other, target_is_directory=True)
        except OSError:
            self.skipTest("symlinks unsupported")
        code, err = self.run_scan(OK)
        self.assertEqual(code, 1)
        self.assertIn(f"{OK}:1: local-pattern", err)
        inside = self.repo / "inside"
        self.write("a.svg", f"{BRAND}\n", root=inside)
        (self.repo / "docs" / "brand2").symlink_to(inside, target_is_directory=True)
        code, err = self.run_scan("docs/brand2/a.svg")
        self.assertEqual(code, 1)
        self.assertIn("inside/a.svg:1: local-pattern", err)

    def test_reported_path_for_absolute_and_outside_paths(self) -> None:
        inside = self.write("docs/other.svg", f"{BRAND}\n")
        self.assertIn("docs/other.svg:1: local-pattern", self.run_scan(str(inside))[1])
        outside = self.write("o.svg", f"{BRAND}\n", root=self.tmp)
        self.assertIn(f"{outside}:1: local-pattern", self.run_scan(str(outside))[1])

    def test_near_miss_is_flagged(self) -> None:
        self.write(OK, f"{NEAR}\n{BRAND}s\n")
        code, err = self.run_scan(OK)
        self.assertEqual(code, 1)
        self.assertIn(f"{OK}:1: local-pattern", err)
        self.assertIn(f"{OK}:2: local-pattern", err)

    def test_commit_message_and_file_name_are_never_excused(self) -> None:
        base = git(self.repo, "rev-parse", "HEAD").strip()
        self.write(OK, "clean\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", f"feat: {BRAND}")
        self.assertIn(" message:1: local-pattern", self.run_scan("--commits", f"{base}..HEAD")[1])
        msg = self.write("msg.txt", f"{BRAND}\n", root=self.tmp)
        self.assertIn("commit message #1:1: local-pattern", self.run_scan("--message-file", str(msg))[1])
        named = f"docs/brand/{BRAND}.svg"
        self.write(named, "clean\n")
        self.assertIn("<path redacted #1>:0: local-pattern", self.run_scan(named)[1])


if __name__ == "__main__":
    unittest.main()
