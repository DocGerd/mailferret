"""Findings of ``doctor``: one line each, every value made printable first."""

from __future__ import annotations

import os
import stat
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from mailferret.registration.runtime import plain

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
        return [f"[{_LABELS[level]}] {plain(text)}" for level, text in self.entries]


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
