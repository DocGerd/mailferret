"""The audit log of writes (A§2.5.7): allowlisted fields, per-process files, rotation, removal."""

from __future__ import annotations

import contextlib
import json
import os
import re
import secrets
import stat
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Final, Literal

from mailferret.approval._fs import PrivateDir, open_private_dir, write_all
from mailferret.approval.errors import ApprovalError
from mailferret.approval.records import format_time, is_valid_id
from mailferret.limits import (
    MAX_AUDIT_FILE_BYTES,
    MAX_AUDIT_KIND_BYTES,
    MAX_CREATE_FOLDER_LEVELS,
    MAX_FOLDER_NAME_BYTES,
    WRITE_MAX_MESSAGES_CEILING,
    WRITE_MAX_RENAME_FOLDERS_CEILING,
)

POSIX: Final = sys.platform != "win32"
_O_NONBLOCK: Final = getattr(os, "O_NONBLOCK", 0)

if sys.platform == "win32":

    def _lock_exclusive(fd: int) -> None:
        """Windows refuses to remove an open file, so there is nothing to lock."""

    def _lock_shared(fd: int) -> None:
        """As above."""

else:
    import fcntl

    def _lock_exclusive(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _lock_shared(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)


Kind = Literal["proposals", "commits"]
Event = Literal["proposed", "expired", "approved", "declined", "started", "result"]

KINDS: Final[tuple[Kind, ...]] = ("proposals", "commits")
EVENT_KIND: Final[dict[str, Kind]] = {
    "proposed": "proposals",
    "expired": "proposals",
    "approved": "commits",
    "declined": "commits",
    "started": "commits",
    "result": "commits",
}
AUDIT_FIELDS: Final = (
    "time",
    "event",
    "id",
    "account",
    "operation",
    "folders",
    "uidvalidity",
    "uids",
    "count",
    "method",
    "outcome",
    "steps",
    "error_code",
    "special_use",
    "target",
)
# A create_folder sends CREATE and SUBSCRIBE per level; a rename one RENAME, then SUBSCRIBE and
# UNSUBSCRIBE per folder.
MAX_STEPS: Final = max(2 * MAX_CREATE_FOLDER_LEVELS, 1 + 2 * WRITE_MAX_RENAME_FOLDERS_CEILING)
MAX_FOLDERS: Final = max(MAX_CREATE_FOLDER_LEVELS + 2, WRITE_MAX_RENAME_FOLDERS_CEILING)
MAX_COUNT: Final = max(WRITE_MAX_MESSAGES_CEILING, WRITE_MAX_RENAME_FOLDERS_CEILING)
MAX_UID: Final = 2**32 - 1

_TOKEN: Final = re.compile(r"[a-z0-9][a-z0-9_.-]{0,63}")
_ACCOUNT: Final = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")
_FILE: Final = re.compile(
    r"(?P<kind>proposals|commits)\.\d{8}T\d{6}Z\.\d+\.[0-9a-f]{8}\.jsonl(?P<tmp>\.tmp)?"
)


def escape_folder(name: str) -> str:
    """ASCII form of a server folder name: backslash, controls and non-ASCII are escaped."""
    parts: list[str] = []
    for char in name:
        code = ord(char)
        if char == "\\":
            parts.append("\\\\")
        elif 0x20 <= code < 0x7F:
            parts.append(char)
        elif code < 0x100:
            parts.append(f"\\x{code:02x}")
        elif code < 0x10000:
            parts.append(f"\\u{code:04x}")
        else:
            parts.append(f"\\U{code:08x}")
    return "".join(parts)


def _token(value: str, pattern: re.Pattern[str]) -> str:
    if type(value) is not str or pattern.fullmatch(value) is None:
        raise ApprovalError("invalid_record")
    return value


def _folder(name: object) -> None:
    if type(name) is not str or len(name.encode("utf-8", "surrogatepass")) > MAX_FOLDER_NAME_BYTES:
        raise ApprovalError("invalid_record")


def _count(value: object, upper: int) -> int:
    if type(value) is not int or not 0 <= value <= upper:
        raise ApprovalError("invalid_record")
    return value


@dataclass(frozen=True, slots=True)
class AuditRecord:
    """One audit line. Only these fields exist; every value is a pattern-bound token or number."""

    event: Event
    id: str
    account: str
    operation: str
    folders: tuple[str, ...] = ()
    uidvalidity: int | None = None
    uids: tuple[int, ...] = ()
    count: int | None = None
    method: str | None = None
    outcome: str | None = None
    steps: tuple[str, ...] = ()
    error_code: str | None = None
    special_use: str | None = None
    target: str | None = None

    def __post_init__(self) -> None:
        if self.event not in EVENT_KIND:
            raise ApprovalError("invalid_record")
        if not is_valid_id(self.id):
            raise ApprovalError("invalid_id")
        _token(self.account, _ACCOUNT)
        _token(self.operation, _TOKEN)
        if len(self.folders) > MAX_FOLDERS:
            raise ApprovalError("invalid_record")
        for folder in self.folders:
            _folder(folder)
        if self.target is not None:
            _folder(self.target)
        if self.uidvalidity is not None:
            _count(self.uidvalidity, MAX_UID)
        if len(self.uids) > WRITE_MAX_MESSAGES_CEILING:
            raise ApprovalError("invalid_record")
        for uid in self.uids:
            _count(uid, MAX_UID)
        if self.count is not None:
            _count(self.count, MAX_COUNT)
        for optional in (self.method, self.outcome, self.error_code, self.special_use):
            if optional is not None:
                _token(optional, _TOKEN)
        if len(self.steps) > MAX_STEPS:
            raise ApprovalError("invalid_record")
        for step in self.steps:
            _token(step, _TOKEN)
        if self.event == "result" and self.outcome is None:
            raise ApprovalError("invalid_record")

    @property
    def kind(self) -> Kind:
        return EVENT_KIND[self.event]

    def to_line(self, moment: float) -> bytes:
        document: dict[str, object] = {
            "time": format_time(datetime.fromtimestamp(moment, UTC)),
            "event": self.event,
            "id": self.id,
            "account": self.account,
            "operation": self.operation,
        }
        if self.folders:
            document["folders"] = [escape_folder(name) for name in self.folders]
        if self.uidvalidity is not None:
            document["uidvalidity"] = self.uidvalidity
        if self.uids:
            document["uids"] = list(self.uids)
        if self.count is not None:
            document["count"] = self.count
        for key in ("method", "outcome"):
            if (value := getattr(self, key)) is not None:
                document[key] = value
        if self.steps:
            document["steps"] = list(self.steps)
        if self.error_code is not None:
            document["error_code"] = self.error_code
        if self.special_use is not None:
            document["special_use"] = self.special_use
        if self.target is not None:
            document["target"] = escape_folder(self.target)
        text = json.dumps(document, ensure_ascii=True, separators=(",", ":"), allow_nan=False)
        return (text + "\n").encode("ascii")


@dataclass(slots=True)
class _OpenFile:
    fd: int
    name: str
    size: int


def _unlink(directory: PrivateDir, name: str) -> bool:
    try:
        directory.unlink(name)
    except OSError:
        # Windows does not say reliably that a peer was first.
        try:
            directory.lstat(name)
        except FileNotFoundError:
            return True
        except OSError:
            return False
        return False
    return True


def _try_remove(directory: PrivateDir, name: str) -> bool:
    """Remove `name` unless a writer still holds it open; True if it is gone."""
    if not POSIX:
        return _unlink(directory, name)
    try:
        fd = directory.open_file(name, os.O_RDONLY | _O_NONBLOCK)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return False
        try:
            _lock_shared(fd)  # shared: a peer removing the same file is not a writer
        except OSError:
            return False
        return _unlink(directory, name)
    finally:
        os.close(fd)


class AuditLog:
    """Appends audit lines; one file per kind per process, kept open and locked."""

    def __init__(
        self,
        directory: Path,
        *,
        clock: Callable[[], float] = time.time,
        pid: int | None = None,
    ) -> None:
        self.directory = directory
        self._clock = clock
        self._pid = os.getpid() if pid is None else pid
        self._files: dict[Kind, _OpenFile] = {}
        self._lock = threading.Lock()

    def append(self, record: AuditRecord) -> None:
        """Write one line and flush it to disk; any failure raises `ApprovalError`."""
        kind = record.kind
        line = record.to_line(self._clock())
        if len(line) > MAX_AUDIT_FILE_BYTES:
            raise ApprovalError("too_large")
        with self._lock:
            try:
                current = self._files.get(kind)
                if current is not None and current.size + len(line) > MAX_AUDIT_FILE_BYTES:
                    self._release(kind)
                    current = None
                if current is None:
                    self._start(kind, line)
                else:
                    write_all(current.fd, line)
                    os.fsync(current.fd)
                    current.size += len(line)
            except ApprovalError:
                self._release(kind)
                raise
            except OSError:
                self._release(kind)
                raise ApprovalError("io") from None

    def close(self) -> None:
        with self._lock:
            for kind in list(self._files):
                self._release(kind)

    def in_use(self) -> frozenset[str]:
        with self._lock:
            return frozenset(open_file.name for open_file in self._files.values())

    def _release(self, kind: Kind) -> None:
        current = self._files.pop(kind, None)
        if current is not None:
            with contextlib.suppress(OSError):
                os.close(current.fd)

    def _start(self, kind: Kind, line: bytes) -> None:
        directory = open_private_dir(self.directory, create=True)
        if directory is None:
            raise ApprovalError("directory")
        with directory:
            stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(self._clock()))
            name = f"{kind}.{stamp}.{self._pid}.{secrets.token_hex(4)}.jsonl"
            first = name + ".tmp" if POSIX else name
            fd = directory.open_file(
                first, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_APPEND, 0o600
            )
            try:
                _lock_exclusive(fd)
                write_all(fd, line)
                os.fsync(fd)
                if POSIX:
                    directory.replace(first, name)
            except BaseException:
                os.close(fd)
                directory.discard(first)
                raise
            self._files[kind] = _OpenFile(fd, name, len(line))
            directory.verify()
            self._prune(directory, kind)

    def _prune(self, directory: PrivateDir, kind: Kind) -> None:
        entries: list[tuple[float, str, int]] = []
        for name in directory.listdir():
            match = _FILE.fullmatch(name)
            if match is None or match["kind"] != kind:
                continue
            try:
                st = directory.lstat(name)
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode):
                entries.append((st.st_mtime, name, st.st_size))
        total = sum(size for _, _, size in entries)
        mine = {open_file.name for open_file in self._files.values()}
        for _, name, size in sorted(entries):
            if total <= MAX_AUDIT_KIND_BYTES:
                break
            if name in mine:
                continue
            if _try_remove(directory, name):
                total -= size
