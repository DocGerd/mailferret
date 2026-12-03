"""Findings of ``doctor``: one line each, every value made printable first."""

from __future__ import annotations

import os
import stat
import sys
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path, PurePath
from typing import Literal

from mailferret.limits import DOCTOR_LINE_CHARS as LINE_CAP
from mailferret.limits import DOCTOR_VALUE_CHARS as VALUE_CAP
from mailferret.limits import MAX_LINK_HOPS
from mailferret.registration.runtime import plain


def printable(value: object) -> str:
    """A value from a config or registration file with control and format characters escaped.

    Not cut here, for the T-11 values the user must read whole; only the line cap (L-60) cuts.
    Put such a value last in its line.
    """
    return plain(str(value))


def shown(value: object, cap: int = VALUE_CAP) -> str:
    """``printable``, cut to ``cap`` characters and saying so, for values that only name a place."""
    text = printable(value)
    return text if len(text) <= cap else f"{text[:cap]} (cut, {len(text)} chars)"


Level = Literal["ok", "info", "warn", "fail"]

_LABELS: dict[Level, str] = {"ok": "ok  ", "info": "info", "warn": "WARN", "fail": "FAIL"}


@dataclass
class Report:
    entries: list[tuple[Level, str]] = field(default_factory=list)

    def add(self, level: Level, text: str) -> None:
        self.entries.append((level, text))

    def ok(self, text: str) -> None:
        self.add("ok", text)

    def info(self, text: str) -> None:
        self.add("info", text)

    def warn(self, text: str) -> None:
        self.add("warn", text)

    def fail(self, text: str) -> None:
        self.add("fail", text)

    @property
    def failed(self) -> bool:
        return any(level == "fail" for level, _ in self.entries)

    def lines(self) -> list[str]:
        return [f"[{_LABELS[level]}] {shown(text, LINE_CAP)}" for level, text in self.entries]


def writable_by_others(info: os.stat_result) -> bool:
    return bool(stat.S_IMODE(info.st_mode) & (stat.S_IWGRP | stat.S_IWOTH))


def posix() -> bool:
    return sys.platform != "win32"


def permission_problems(path: Path, *, owner: int | None = None) -> list[str]:
    """What is loose about ``path``: group/other-writable, or owned by another user (T-11)."""
    if not posix():
        return []
    try:
        info = path.stat()
    except OSError:
        return []
    problems = []
    if writable_by_others(info):
        problems.append(f"{path.name} is writable by group or others")
    if owner is not None and info.st_uid != owner:
        problems.append(f"{path.name} is owned by another user")
    return problems


@dataclass(frozen=True)
class LinkWalk:
    homes: frozenset[Path]
    final: Path
    complete: bool


def resolve_links(path: Path) -> LinkWalk:
    """Resolve ``path`` as the kernel does, noting the real directory holding each symlink.

    ``..`` is applied to the already resolved directory, never lexically. More than a fixed
    number of links is reported incomplete.
    """
    parts = PurePath(os.path.join(os.getcwd(), path)).parts
    resolved = Path(parts[0])
    queue = deque(parts[1:])
    homes: set[Path] = set()
    hops = 0
    while queue:
        part = queue.popleft()
        if part == "..":
            resolved = resolved.parent
            continue
        candidate = resolved / part
        if not candidate.is_symlink():
            resolved = candidate
            continue
        hops += 1
        try:
            target = PurePath(os.readlink(candidate))
        except OSError:
            return LinkWalk(frozenset(homes), candidate, False)
        if hops > MAX_LINK_HOPS:
            return LinkWalk(frozenset(homes), candidate, False)
        homes.add(resolved)
        if target.is_absolute():
            resolved = Path(target.parts[0])
            queue.extendleft(reversed(target.parts[1:]))
        else:
            queue.extendleft(reversed(target.parts))
    return LinkWalk(frozenset(homes), resolved, True)
