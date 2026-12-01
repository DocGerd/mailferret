"""Persistent auth-failed markers per ``<login>@<host>``, shared by every server process (T-16).

Two kinds of file per key. ``auth-failed-*`` holds an explicit server rejection and stays until
``clear``. ``auth-paused-*.<generation>.json`` holds a login attempt and blocks for
``auth_pause_seconds`` (L-33) by the stamp inside it.

The attempt is *claimed* before the login line leaves: a create-only link of the next
generation's file, which exactly one of any number of racing processes wins. Nobody overwrites
or deletes a generation but its owner (nonce-checked), and an expired or ended record is
reclaimed by claiming the next generation, never by replacing it, so the claim is atomic and
no stale view can take a held one. The highest generation is never deleted or rewritten by
anyone but its owner (``clear`` releases it by claiming the next one as ended), so numbers
are never reused (bar the rename fallback of ``_adopt``: a full disk without hard links,
where a ``clear`` in between can still let two claims overlap): a stale claim lands on a lower
name and gives itself back. No claim, no
login: a data directory that cannot be written, or a process killed mid-login, never lets a
second login go out. After the outcome the owner ends its record (success, nothing sent),
restamps it (no tagged answer) or writes the rejection.

``blocked`` reads the rejection file, the highest generation (held also while a lower record
is still in flight) and this process's own record and takes the strictest. A file that
cannot be trusted (unreadable, not a regular file, malformed or absurd stamp, odd name) counts
as a rejection. A stamp in the future stays in force until it has aged out.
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
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal

from mailferret.auth.errors import AttemptNotRecorded, AuthFailed, LoginPaused
from mailferret.credentials import EntryKey
from mailferret.limits import FLOORS, MARKER_MAX_BYTES

MarkerKind = Literal["rejected", "indeterminate"]
_MAX_STAMP: Final = 32_503_680_000.0  # the year 3000
_MAX_GENERATION: Final = 10**12
_CLAIM_ROUNDS: Final = 16

Held = Literal["free", "held", "untrusted"]
Claim = Literal["won", "exists", "failed"]


def _digest(key: EntryKey) -> str:
    return hashlib.sha256(key.username.encode()).hexdigest()[:32]


def rejection_path(data_dir: Path, key: EntryKey) -> Path:
    return data_dir / f"auth-failed-{_digest(key)}.json"


def attempt_path(data_dir: Path, key: EntryKey, generation: int) -> Path:
    return data_dir / f"auth-paused-{_digest(key)}.{generation}.json"


def marker_path(data_dir: Path, key: EntryKey, kind: MarkerKind = "rejected") -> Path:
    """The rejection file, or the first attempt generation."""
    return rejection_path(data_dir, key) if kind == "rejected" else attempt_path(data_dir, key, 1)


@dataclass(frozen=True)
class Attempt:
    """A claimed login attempt: only its owner may end or restamp it."""

    key: EntryKey
    generation: int
    nonce: str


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
        self._unwritten: set[str] = set()

    def blocked(self, key: EntryKey) -> MarkerKind | None:
        """The strictest marker in force for ``key``, or ``None``."""
        _, state = self._top(key)
        if self._rejection_in_force(key) or state == "untrusted":
            return "rejected"
        return "indeterminate" if state == "held" else None

    def begin_attempt(self, key: EntryKey) -> Attempt:
        """Claim the attempt before its login line leaves.

        Raises ``AuthFailed`` (a rejection is in force), ``LoginPaused`` (another attempt is) or
        ``AttemptNotRecorded`` (the claim cannot be written): in each case no login is sent.
        """
        nonce = secrets.token_hex(8)
        for _ in range(_CLAIM_ROUNDS):
            generation, state = self._top(key)
            if self._rejection_in_force(key) or state == "untrusted":
                raise AuthFailed("blocked", key.account_id)
            if state == "held":
                raise LoginPaused
            outcome = self._claim(key, generation + 1, nonce)
            if outcome == "failed":
                raise AttemptNotRecorded
            if outcome == "exists":
                continue
            attempt = Attempt(key, generation + 1, nonce)
            if self._generations(key)[0][-1:] != [attempt.generation]:
                self._finish(attempt, ended=True)
                raise LoginPaused
            if self._rejection_in_force(key):
                self._finish(attempt, ended=True)
                raise AuthFailed("blocked", key.account_id)
            self._prune(key, attempt.generation)
            return attempt
        raise LoginPaused

    def end_attempt(self, attempt: Attempt) -> None:
        """Nothing was answered wrongly: release the claim (a rejection is kept apart)."""
        self._finish(attempt, ended=True)

    def restamp(self, attempt: Attempt) -> None:
        """No tagged answer: the pause runs from now."""
        self._finish(attempt, ended=False)

    def record_rejected(self, key: EntryKey, attempt: Attempt | None = None) -> bool:
        """Persist a rejection; ``False``: only this process knows, the claim stays.

        When the new file cannot be written (a full disk), the owner's own attempt file is
        hard-linked to the rejection path instead (renamed where links are unavailable): neither
        needs free space. A link keeps the attempt file as the generation's high-water mark; a
        rename does not, which ``begin_attempt``'s rejection re-check covers.
        """
        payload = self._payload(key, "", ended=False)
        if self._publish(rejection_path(self._dir, key), payload):
            return True
        if attempt is not None and self._adopt(attempt):
            return True
        with self._lock:
            self._unwritten.add(key.username)
        return False

    def _adopt(self, attempt: Attempt) -> bool:
        path = attempt_path(self._dir, attempt.key, attempt.generation)
        body = self._read(path, attempt.key)
        if not isinstance(body, dict) or body.get("nonce") != attempt.nonce:
            return False
        target = rejection_path(self._dir, attempt.key)
        try:
            os.link(path, target)
        except FileExistsError:
            return True
        except OSError:
            try:
                os.replace(path, target)
            except OSError:
                return False
        return True

    def clear(self, key: EntryKey) -> None:
        """For `auth set`, `setup` and `auth retry`.

        Removes the rejection and the attempt records that are not in flight. The highest
        generation stays as the high-water mark that keeps numbers from being reused: an ended
        or expired one as it is, a malformed or far-future one released by claiming the next
        generation and ending that claim unless the top turns out to be in flight after all
        (never by rewriting it: its owner may still be writing). A record in flight stays, since
        that login may be on the wire, and so does a newer generation than the one observed.
        ``blocked`` reports what remains.
        """
        with self._lock:
            self._unwritten.discard(key.username)
        rejection_path(self._dir, key).unlink(missing_ok=True)
        top, _ = self._top(key)
        for generation in self._generations(key)[0]:
            if generation > top:
                continue
            path = attempt_path(self._dir, key, generation)
            if generation < top:
                if not self._in_flight(self._read(path, key)):
                    path.unlink(missing_ok=True)
            else:
                self._release_top(generation, key)

    def _release_top(self, top: int, key: EntryKey) -> None:
        path = attempt_path(self._dir, key, top)
        body = self._read(path, key)
        if body is None or self._in_flight(body):
            return
        if isinstance(body, dict) and self._body_state(body) == "free":
            return
        nonce = secrets.token_hex(8)
        if top + 1 >= _MAX_GENERATION:
            raise OSError(f"cannot release generation {top}")
        outcome = self._claim(key, top + 1, nonce)
        if outcome == "failed":
            raise OSError(f"cannot release generation {top}")
        if outcome == "won" and not self._in_flight(self._read(path, key)):
            self._finish(Attempt(key, top + 1, nonce), ended=True)

    def _in_flight(self, body: dict[str, object] | Literal[False] | None) -> bool:
        """A trusted, un-ended record that has not aged out and is stamped at most one pause ahead.

        A small backwards clock step must not release a login still in progress.
        """
        if not isinstance(body, dict) or self._body_state(body) != "held":
            return False
        at = body["at"]
        return isinstance(at, int | float) and at - self._clock() <= self._pause

    def _rejection_in_force(self, key: EntryKey) -> bool:
        with self._lock:
            kept = key.username in self._unwritten
        return kept or self._read(rejection_path(self._dir, key), key) is not None

    def _payload(self, key: EntryKey, nonce: str, *, ended: bool) -> bytes:
        body = {"username": key.username, "nonce": nonce, "at": self._clock(), "ended": ended}
        return json.dumps(body).encode()

    def _generations(self, key: EntryKey) -> tuple[list[int], bool]:
        """The attempt generations on disk, ascending, and whether every name parsed."""
        prefix = f"auth-paused-{_digest(key)}."
        found: list[int] = []
        clean = True
        try:
            names = [p.name for p in self._dir.glob(f"{prefix}*")]
        except OSError:
            return [], False
        for name in names:
            middle = name[len(prefix) :].removesuffix(".json")
            if (
                name.endswith(".json")
                and middle.isascii()
                and middle.isdigit()
                and middle == str(int(middle))
                and int(middle) < _MAX_GENERATION
            ):
                found.append(int(middle))
            else:
                clean = False
        return sorted(found), clean

    def _top(self, key: EntryKey) -> tuple[int, Held]:
        """The highest generation and whether it, or a lower one still held, holds the account."""
        generations, clean = self._generations(key)
        top = generations[-1] if generations else 0
        if not clean:
            return top, "untrusted"
        if not generations:
            return 0, "free"
        body = self._read(attempt_path(self._dir, key, top), key)
        if body is False:
            return top, "untrusted"
        state = "free" if body is None else self._body_state(body)
        if state == "free" and self._lower_held(key, generations[:-1]):
            return top, "held"
        return top, state

    def _lower_held(self, key: EntryKey, lower: list[int]) -> bool:
        """An owner's record under a released top (see ``_release_top``) still holds the account."""
        for generation in lower:
            body = self._read(attempt_path(self._dir, key, generation), key)
            if self._in_flight(body):
                return True
        return False

    def _body_state(self, body: dict[str, object]) -> Held:
        if body.get("ended") is True:
            return "free"
        at = body.get("at")
        if isinstance(at, bool) or not isinstance(at, int | float):
            return "untrusted"
        if not math.isfinite(at) or not 0 <= at <= _MAX_STAMP:
            return "untrusted"
        return "held" if self._clock() - at < self._pause else "free"

    @staticmethod
    def _read(path: Path, key: EntryKey) -> dict[str, object] | Literal[False] | None:
        """The file's body, ``None`` if absent, ``False`` if it exists but cannot be trusted."""
        flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
        try:
            fd = os.open(path, flags)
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

    def _claim(self, key: EntryKey, generation: int, nonce: str, *, ended: bool = False) -> Claim:
        path = attempt_path(self._dir, key, generation)
        payload = self._payload(key, nonce, ended=ended)
        tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
        try:
            self._dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            self._write_tmp(tmp, payload)
            try:
                os.link(tmp, path)
            except FileExistsError:
                return "exists"
            except OSError:
                return self._claim_in_place(path, payload)
        except OSError:
            return "failed"
        finally:
            with contextlib.suppress(OSError):
                tmp.unlink()
        return "won"

    @staticmethod
    def _claim_in_place(path: Path, payload: bytes) -> Claim:
        """Where hard links are unavailable: create-exclusive. A reader that catches the file
        half written finds it untrusted, which blocks (fail closed)."""
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            return "exists"
        except OSError:
            return "failed"
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(payload)
        except OSError:
            with contextlib.suppress(OSError):
                path.unlink()
            return "failed"
        return "won"

    def _finish(self, attempt: Attempt, *, ended: bool) -> None:
        """Rewrite the owner's own file; a file that is gone or holds another nonce is left."""
        path = attempt_path(self._dir, attempt.key, attempt.generation)
        body = self._read(path, attempt.key)
        if not isinstance(body, dict) or body.get("nonce") != attempt.nonce:
            return
        self._publish(path, self._payload(attempt.key, attempt.nonce, ended=ended))

    def _prune(self, key: EntryKey, keep: int) -> None:
        for generation in self._generations(key)[0]:
            if generation < keep:
                with contextlib.suppress(OSError):
                    attempt_path(self._dir, key, generation).unlink(missing_ok=True)

    def _publish(self, path: Path, payload: bytes) -> bool:
        tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
        try:
            self._dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            self._write_tmp(tmp, payload)
            os.replace(tmp, path)
        except OSError:
            with contextlib.suppress(OSError):
                tmp.unlink()
            return False
        return True

    @staticmethod
    def _write_tmp(tmp: Path, payload: bytes) -> None:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
