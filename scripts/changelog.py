#!/usr/bin/env python3
"""Validate changelog.d fragments and CHANGELOG.md, fold fragments into a release, print notes.

Exit: 0 ok, 1 problems found or nothing to do.
"""

from __future__ import annotations

import argparse
import datetime
import re
import sys
from dataclasses import dataclass
from pathlib import Path

CATEGORIES = ("added", "changed", "deprecated", "removed", "fixed", "security")
FRAGMENT = re.compile(r"([0-9]+)(?:-([0-9]+))?\.([a-z]+)\.md")
BODY = re.compile(r".*\(#\d[^()]*\)\.?")
REFERENCE = re.compile(r"\(([^()]*)\)\.?")
VERSION = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
HEADING = re.compile(r"## \[([^\]]+)\](?: - (\S+))?")
LINK = re.compile(r"\[([^\]]+)\]: (\S+)")
SUBHEADING = re.compile(r"### (.*\S)")
UNRELEASED = "Unreleased"


class ChangelogError(Exception):
    def __init__(self, problems: list[str]) -> None:
        super().__init__("\n".join(problems))
        self.problems = problems


@dataclass
class Section:
    label: str
    date: str | None
    lines: list[str]


@dataclass
class Document:
    header: list[str]
    sections: list[Section]
    links: dict[str, str]


@dataclass
class Fragment:
    path: Path
    category: str
    body: str


def vkey(version: str) -> tuple[int, ...]:
    return tuple(int(p) for p in version.split("."))


def valid_date(value: str) -> bool:
    if not DATE.fullmatch(value):
        return False
    try:
        datetime.date.fromisoformat(value)
    except ValueError:
        return False
    return True


def parse(text: str) -> tuple[Document, list[str]]:
    lines = text.splitlines()
    end = len(lines)
    while end and (not lines[end - 1].strip() or LINK.fullmatch(lines[end - 1])):
        end -= 1
    problems: list[str] = []
    links: dict[str, str] = {}
    for line in lines[end:]:
        m = LINK.fullmatch(line)
        if m:
            if m[1] in links:
                problems.append(f"CHANGELOG.md: duplicate link definition [{m[1]}]")
            links[m[1]] = m[2]
    header: list[str] = []
    sections: list[Section] = []
    for line in lines[:end]:
        if line.startswith("## "):
            m = HEADING.fullmatch(line)
            if not m:
                problems.append(f"CHANGELOG.md: malformed section heading {line!r}")
            sections.append(Section(m[1], m[2], []) if m else Section("?", None, []))
        elif sections:
            sections[-1].lines.append(line)
        else:
            header.append(line)
    return Document(header, sections, links), problems


def categories_of(section: Section) -> list[str]:
    return [m[1] for line in section.lines if (m := SUBHEADING.fullmatch(line))]


def empty_categories(section: Section) -> list[str]:
    out: list[str] = []
    current: str | None = None
    has_bullet = False
    for line in [*section.lines, "### "]:
        m = SUBHEADING.fullmatch(line)
        if m or line.startswith("###"):
            if current is not None and not has_bullet:
                out.append(current)
            current = m[1] if m else None
            has_bullet = False
        elif line.startswith("- "):
            has_bullet = True
    return out


def check_document(doc: Document) -> list[str]:
    problems: list[str] = []
    if not doc.sections or doc.sections[0].label != UNRELEASED:
        problems.append("CHANGELOG.md: the first section must be [Unreleased]")
    versions: list[str] = []
    for i, s in enumerate(doc.sections):
        if s.label == UNRELEASED:
            if i:
                problems.append("CHANGELOG.md: [Unreleased] must be the first and only one")
            if s.date is not None:
                problems.append("CHANGELOG.md: [Unreleased] takes no date")
        elif s.label != "?":
            if not VERSION.fullmatch(s.label):
                problems.append(f"CHANGELOG.md: [{s.label}] is not X.Y.Z")
                continue
            versions.append(s.label)
            if s.date is None or not valid_date(s.date):
                problems.append(f"CHANGELOG.md: [{s.label}] needs a valid ` - YYYY-MM-DD` date")
        cats = categories_of(s)
        for cat in sorted({c for c in cats if cats.count(c) > 1}):
            problems.append(f"CHANGELOG.md: [{s.label}] has more than one ### {cat}")
        problems += [
            f"CHANGELOG.md: [{s.label}] has a malformed category heading {line!r}"
            for line in s.lines
            if line.startswith("###") and not SUBHEADING.fullmatch(line)
        ]
        for cat in empty_categories(s):
            problems.append(f"CHANGELOG.md: [{s.label}] has no bullet under ### {cat}")
        for cat in cats:
            if cat.lower() not in CATEGORIES:
                problems.append(f"CHANGELOG.md: [{s.label}] has unknown category ### {cat}")
    keys = [vkey(v) for v in versions]
    if keys != sorted(set(keys), reverse=True):
        problems.append("CHANGELOG.md: versions must be unique and newest first")
    return problems + check_links(doc, versions)


def check_links(doc: Document, versions: list[str]) -> list[str]:
    labels = [UNRELEASED, *versions]
    problems = [f"CHANGELOG.md: no link definition for [{x}]" for x in labels if x not in doc.links]
    problems += [
        f"CHANGELOG.md: link definition [{x}] has no section" for x in doc.links if x not in labels
    ]
    base, sep, _ = doc.links.get(UNRELEASED, "").partition("/compare/")
    if not versions:
        return problems
    if not sep:
        return [*problems, "CHANGELOG.md: [Unreleased] link must be <repo>/compare/vX.Y.Z...HEAD"]
    for label, expected in expected_links(base, versions).items():
        got = doc.links.get(label)
        if got is not None and got != expected:
            problems.append(f"CHANGELOG.md: [{label}] link is {got}, expected {expected}")
    return problems


def expected_links(base: str, versions: list[str]) -> dict[str, str]:
    out = {UNRELEASED: f"{base}/compare/v{versions[0]}...HEAD"}
    for i, v in enumerate(versions):
        older = versions[i + 1] if i + 1 < len(versions) else None
        out[v] = f"{base}/compare/v{older}...v{v}" if older else f"{base}/releases/tag/v{v}"
    return out


def number(digits: str) -> str:
    return digits.lstrip("0") or "0"


def references(body: str) -> set[str]:
    groups = REFERENCE.findall(body)
    if not groups:
        return set()
    return {number(n) for n in re.findall(r"(?<![\w/])#([0-9]+)", groups[-1])}


def read_fragments(directory: Path) -> tuple[list[Fragment], list[str]]:
    problems: list[str] = []
    found: list[tuple[tuple[int, str, int, str], Fragment]] = []
    paths = (
        sorted(p for p in directory.iterdir() if p.name != "README.md")
        if directory.is_dir()
        else []
    )
    for path in paths:
        name = f"{directory.name}/{path.name}"
        m = FRAGMENT.fullmatch(path.name)
        if not m or m[3] not in CATEGORIES or not path.is_file():
            problems.append(f"{name}: name must be <number>[-N].<{'|'.join(CATEGORIES)}>.md")
            continue
        try:
            body = path.read_text(encoding="utf-8").removesuffix("\n")
        except (OSError, UnicodeDecodeError) as exc:
            problems.append(f"{name}: unreadable: {exc}")
            continue
        if not body.strip():
            problems.append(f"{name}: empty")
        elif len(body.splitlines()) != 1:
            problems.append(f"{name}: must be exactly one line")
        elif body != body.strip() or body.startswith(("- ", "#")):
            problems.append(f"{name}: no surrounding space, list marker or heading")
        elif not BODY.fullmatch(body):
            problems.append(f"{name}: must end with the reference, e.g. (#123)")
        elif number(m[1]) not in references(body):
            problems.append(
                f"{name}: the file number must be a reference in the body, e.g. (#{m[1]})"
            )
        else:
            key = (len(number(m[1])), number(m[1]), len(number(m[2] or "0")), number(m[2] or "0"))
            found.append((key, Fragment(path, m[3], body)))
    return [f for _, f in sorted(found, key=lambda t: (t[0], t[1].category))], problems


def load(root: Path) -> tuple[Document, list[str]]:
    try:
        text = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ChangelogError([f"CHANGELOG.md: {exc}"]) from exc
    return parse(text)


def check(root: Path) -> list[str]:
    _, problems = read_fragments(root / "changelog.d")
    try:
        doc, parse_problems = load(root)
    except ChangelogError as exc:
        return [*problems, *exc.problems]
    return [*problems, *parse_problems, *check_document(doc)]


def section_bullets(section: Section) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    current: str | None = None
    for line in section.lines:
        m = SUBHEADING.fullmatch(line)
        if m:
            current = m[1].lower()
            out.setdefault(current, [])
        elif not line.strip():
            continue
        elif current and line.startswith("- "):
            out[current].append(line)
        elif current and out[current] and line.startswith(("  ", "\t")):
            out[current][-1] += "\n" + line
        else:
            raise ChangelogError([f"CHANGELOG.md: [Unreleased] holds unparsable line {line!r}"])
    return out


def refuse_symlinks(root: Path) -> None:
    directory = root / "changelog.d"
    links = [p for p in (root / "CHANGELOG.md", directory) if p.is_symlink()]
    if not directory.is_symlink() and directory.is_dir():
        links += [p for p in directory.iterdir() if p.is_symlink()]
    if links:
        raise ChangelogError([f"{p.name}: is a symlink; refusing to release" for p in links])


def release(root: Path, version: str, date: str) -> None:
    refuse_symlinks(root)
    problems = check(root)
    if not VERSION.fullmatch(version):
        problems.append(f"{version!r} is not X.Y.Z")
    if not valid_date(date):
        problems.append(f"{date!r} is not YYYY-MM-DD")
    if problems:
        raise ChangelogError(problems)
    doc, _ = load(root)
    versions = [s.label for s in doc.sections[1:]]
    if versions and vkey(version) <= vkey(versions[0]):
        raise ChangelogError([f"{version} is not newer than the latest release {versions[0]}"])
    fragments, _ = read_fragments(root / "changelog.d")
    bullets = section_bullets(doc.sections[0])
    for f in fragments:
        bullets.setdefault(f.category, []).append(f"- {f.body}")
    if not any(bullets.values()):
        raise ChangelogError(["nothing to release: no fragments and no [Unreleased] bullets"])
    new = [f"## [{version}] - {date}", ""]
    for cat in CATEGORIES:
        if bullets.get(cat):
            new += [f"### {cat.capitalize()}", "", *bullets[cat], ""]
    base, sep, _ = doc.links[UNRELEASED].partition("/compare/")
    if not sep:
        raise ChangelogError(
            ["CHANGELOG.md: [Unreleased] link must be <repo>/compare/vX.Y.Z...HEAD"]
        )
    out = [*doc.header, f"## [{UNRELEASED}]", "", *new]
    for s in doc.sections[1:]:
        out += [f"## [{s.label}] - {s.date}", *s.lines]
    while not out[-1].strip():
        out.pop()
    links = expected_links(base, [version, *versions])
    text = "\n".join([*out, "", *(f"[{k}]: {v}" for k, v in links.items())]) + "\n"
    again, again_problems = parse(text)
    result = [*again_problems, *check_document(again)]
    if result:
        raise ChangelogError(["refusing to write an inconsistent CHANGELOG.md:", *result])
    (root / "CHANGELOG.md").write_text(text, encoding="utf-8")
    for f in fragments:
        f.path.unlink()


def notes(root: Path, version: str) -> str:
    doc, _ = load(root)
    for s in doc.sections:
        if s.label == version and version != UNRELEASED:
            body = "\n".join(s.lines).strip()
            if not any(line.startswith("- ") for line in body.splitlines()):
                raise ChangelogError([f"CHANGELOG.md: [{version}] has no bullet"])
            return body + "\n"
    raise ChangelogError([f"CHANGELOG.md: no section [{version}]"])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--release", metavar="X.Y.Z")
    mode.add_argument("--notes", metavar="X.Y.Z")
    parser.add_argument("--date", metavar="YYYY-MM-DD")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args(argv)
    root = args.root.resolve()
    try:
        if args.date and not args.release:
            raise ChangelogError(["--date only goes with --release"])
        if args.check:
            problems = check(root)
            if problems:
                raise ChangelogError(problems)
            print("changelog ok")
        elif args.release:
            release(root, args.release, args.date or datetime.date.today().isoformat())
            print(f"released {args.release}")
        else:
            sys.stdout.write(notes(root, args.notes))
    except ChangelogError as exc:
        for problem in exc.problems:
            print(problem, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
