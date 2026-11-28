"""Persistent auth-failed markers per ``<login>@<host>``, shared by every server process (T-16).

Two files per key, so no writer replaces the other kind: ``auth-failed-*`` holds an explicit
server rejection and stays until ``clear``; ``auth-paused-*`` holds a login attempt and blocks
for ``auth_pause_seconds`` (L-33) by the stamp inside it. The attempt is recorded *before* the
login line leaves (``begin_attempt``; no record, no login), so a process killed mid-login, or a
data directory that cannot be written, never lets a second login go out. After the outcome the
record is dropped (success, nothing sent) or kept (no tagged answer); a rejection becomes
``auth-failed-*``. ``blocked`` reads both files and this process's own record and takes the
strictest. A marker that cannot be trusted (unreadable, not a regular file, malformed or absurd
stamp) counts as a rejection. A stamp in the future stays in force until it has aged out.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import math
import os
import secrets
import stat
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Final, Literal

from mailferret.auth.errors import AttemptNotRecorded
from mailferret.credentials import EntryKey
from mailferret.limits import FLOORS, MARKER_MAX_BYTES

MarkerKind = Literal["rejected", "indeterminate"]
_PREFIX: Final[dict[MarkerKind, str]] = {
    "rejected": "auth-failed-",
    "indeterminate": "auth-paused-",
}
_MAX_STAMP: Final = 32_503_680_000.0  # the year 3000


def marker_path(data_dir: Path, key: EntryKey, kind: MarkerKind = "rejected") -> Path:
    digest = hashlib.sha256(key.username.encode()).hexdigest()[:32]
    return data_dir / f"{_PREFIX[kind]}{digest}.json"


class AuthMarkers:
    def __init__(
        self,
        data_dir: Path,
        clock: Callable[[], float] = time.time,
        pause_seconds: int = FLOORS["auth_pause_seconds"],
    ) -> None:
        self._dir = data_dir
        self._clock = clock
        self._pause = max(pause_seconds, FLOORS["auth_pause_seconds"])
        self._lock = threading.Lock()
        self._unwritten: dict[tuple[str, MarkerKind], float] = {}

    def blocked(self, key: EntryKey) -> MarkerKind | None:
        """The strictest marker in force for ``key``, or ``None``."""
        with self._lock:
            kept = {kind: self._unwritten.get((key.username, kind)) for kind in _PREFIX}
        paused = self._paused(key)
        if self._rejected(key) or kept["rejected"] is not None or paused is False:
            return "rejected"
        stamps = [at for at in (paused, kept["indeterminate"]) if at is not None]
        if any(self._clock() - at < self._pause for at in stamps):
            return "indeterminate"
        return None

    def begin_attempt(self, key: EntryKey) -> None:
        """Record the attempt before its login line leaves; raises if it cannot be persisted."""
        if not self._write(key, "indeterminate"):
            raise AttemptNotRecorded

    def end_attempt(self, key: EntryKey) -> None:
        """Nothing was answered wrongly: drop the attempt record (a rejection is kept apart)."""
        with self._lock:
            self._unwritten.pop((key.username, "indeterminate"), None)
        with contextlib.suppress(OSError):
            marker_path(self._dir, key, "indeterminate").unlink(missing_ok=True)

    def record_rejected(self, key: EntryKey) -> bool:
        """Persist a rejection; ``False``: only this process knows, the attempt record stays."""
        if self._write(key, "rejected"):
            return True
        self._keep(key, "rejected")
        return False

    def record_indeterminate(self, key: EntryKey) -> None:
        """Restamp the attempt at the end of an unanswered login."""
        if not self._write(key, "indeterminate"):
            self._keep(key, "indeterminate")

    def clear(self, key: EntryKey) -> None:
        """For `auth set`, `setup` and `auth retry`; raises ``OSError`` if a file stays."""
        with self._lock:
            for kind in _PREFIX:
                self._unwritten.pop((key.username, kind), None)
        for kind in _PREFIX:
            marker_path(self._dir, key, kind).unlink(missing_ok=True)

    def _keep(self, key: EntryKey, kind: MarkerKind) -> None:
        with self._lock:
            self._unwritten[(key.username, kind)] = self._clock()

    def _load(self, key: EntryKey, kind: MarkerKind) -> dict[str, object] | Literal[False] | None:
        """The file's body, ``None`` if absent, ``False`` if it exists but cannot be trusted."""
        flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
        try:
            fd = os.open(marker_path(self._dir, key, kind), flags)
        except (FileNotFoundError, NotADirectoryError):
            return None
        except OSError:
            return False
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return False
            raw = os.read(fd, MARKER_MAX_BYTES + 1)
        except OSError:
            return False
        finally:
            os.close(fd)
        try:
            body = json.loads(raw) if len(raw) <= MARKER_MAX_BYTES else None
        except (ValueError, RecursionError):
            return False
        if not isinstance(body, dict) or body.get("username") != key.username:
            return False
        return body

    def _rejected(self, key: EntryKey) -> bool:
        return self._load(key, "rejected") is not None

    def _paused(self, key: EntryKey) -> float | Literal[False] | None:
        """The stamp, ``None`` if absent, ``False`` if the file cannot be trusted."""
        body = self._load(key, "indeterminate")
        if body is None or body is False:
            return body
        at = body.get("at")
        if isinstance(at, bool) or not isinstance(at, int | float):
            return False
        if not math.isfinite(at) or not 0 <= at <= _MAX_STAMP:
            return False
        return float(at)

    def _write(self, key: EntryKey, kind: MarkerKind) -> bool:
        path = marker_path(self._dir, key, kind)
        tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
        payload = json.dumps({"username": key.username, "kind": kind, "at": self._clock()}).encode()
        try:
            self._dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as handle:
                handle.write(payload)
            os.replace(tmp, path)
        except OSError:
            with contextlib.suppress(OSError):
                tmp.unlink()
            return False
        return True
