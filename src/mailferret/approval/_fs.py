"""Private directory and file primitives shared by the store and the audit log."""

from __future__ import annotations

import contextlib
import os
import stat
import sys
from pathlib import Path
from typing import Final

from mailferret.approval.errors import ApprovalError

_O_BINARY: Final = getattr(os, "O_BINARY", 0)
_O_CLOEXEC: Final = getattr(os, "O_CLOEXEC", 0)
_O_NOFOLLOW: Final = getattr(os, "O_NOFOLLOW", 0)
_O_NONBLOCK: Final = getattr(os, "O_NONBLOCK", 0)
_O_DIRECTORY: Final = getattr(os, "O_DIRECTORY", 0)
_REPARSE: Final = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
_CHUNK: Final = 1 << 20

Ident = tuple[int, int]


def _ident(st: os.stat_result) -> Ident:
    return (st.st_dev, st.st_ino)


def _is_link(st: os.stat_result) -> bool:
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & _REPARSE)


def _check_owner_and_mode(st: os.stat_result) -> None:
    if sys.platform == "win32":
        return
    if st.st_uid != os.geteuid():
        raise ApprovalError("owner")
    if st.st_mode & 0o077:
        raise ApprovalError("mode")


def write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = os.write(fd, view[:_CHUNK])
        if written <= 0:
            raise ApprovalError("io")
        view = view[written:]


def _checked_name(name: str) -> str:
    if not name or name in {".", ".."} or "/" in name or "\\" in name or "\0" in name:
        raise ApprovalError("invalid_id")
    return name


class PrivateDir:
    """A directory checked once; every file operation is relative to it.

    On POSIX the directory is held as a file descriptor opened without following a symlink and
    checked with fstat, so a later swap of the path changes nothing. On Windows the path is
    checked with lstat before and after (`verify`); a directory that pre-existed is not checked
    for its access list.
    """

    def __init__(self, path: Path, fd: int | None, ident: Ident) -> None:
        self.path = path
        self._fd = fd
        self._ident = ident

    def __enter__(self) -> PrivateDir:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        if self._fd is not None:
            fd, self._fd = self._fd, None
            os.close(fd)

    def verify(self) -> None:
        try:
            st = os.lstat(self.path)
        except OSError:
            raise ApprovalError("changed") from None
        if _is_link(st) or not stat.S_ISDIR(st.st_mode) or _ident(st) != self._ident:
            raise ApprovalError("changed")

    def open_file(self, name: str, flags: int, mode: int = 0o600) -> int:
        _checked_name(name)
        flags |= _O_BINARY | _O_CLOEXEC | _O_NOFOLLOW
        if self._fd is not None:
            return os.open(name, flags, mode, dir_fd=self._fd)
        return os.open(self.path / name, flags, mode)

    def lstat(self, name: str) -> os.stat_result:
        _checked_name(name)
        if self._fd is not None:
            return os.lstat(name, dir_fd=self._fd)
        return os.lstat(self.path / name)

    def unlink(self, name: str) -> None:
        _checked_name(name)
        if self._fd is not None:
            os.unlink(name, dir_fd=self._fd)
        else:
            os.unlink(self.path / name)

    def replace(self, src: str, dst: str) -> None:
        _checked_name(src)
        _checked_name(dst)
        if self._fd is not None:
            os.replace(src, dst, src_dir_fd=self._fd, dst_dir_fd=self._fd)
        else:
            os.replace(self.path / src, self.path / dst)

    def listdir(self) -> list[str]:
        try:
            return os.listdir(self._fd if self._fd is not None else self.path)
        except OSError:
            raise ApprovalError("io") from None

    def read_file(self, name: str, limit: int) -> bytes | None:
        """The bytes of a regular file of the user, or None if absent; anything else raises."""
        if self._fd is None:
            try:
                before = self.lstat(name)
            except FileNotFoundError:
                return None
            except OSError:
                raise ApprovalError("io") from None
            if _is_link(before) or not stat.S_ISREG(before.st_mode):
                raise ApprovalError("not_regular")
        try:
            fd = self.open_file(name, os.O_RDONLY | _O_NONBLOCK)
        except FileNotFoundError:
            return None
        except OSError:
            raise ApprovalError("not_regular") from None
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise ApprovalError("not_regular")
            _check_owner_and_mode(st)
            if st.st_size > limit:
                raise ApprovalError("too_large")
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = os.read(fd, min(_CHUNK, limit + 1 - total))
                if not chunk:
                    break
                total += len(chunk)
                if total > limit:
                    raise ApprovalError("too_large")
                chunks.append(chunk)
        except OSError:
            raise ApprovalError("io") from None
        finally:
            os.close(fd)
        return b"".join(chunks)

    def write_atomic(self, name: str, tmp: str, data: bytes, *, replace_existing: bool) -> None:
        """Create `tmp` exclusively with mode 0600, then rename it over `name`."""
        if not replace_existing:
            try:
                self.lstat(name)
            except FileNotFoundError:
                pass
            except OSError:
                raise ApprovalError("io") from None
            else:
                raise ApprovalError("exists")
        try:
            fd = self.open_file(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except OSError:
            raise ApprovalError("io") from None
        try:
            try:
                write_all(fd, data)
                os.fsync(fd)
            finally:
                os.close(fd)
            self.replace(tmp, name)
        except OSError:
            self.discard(tmp)
            raise ApprovalError("io") from None
        except ApprovalError:
            self.discard(tmp)
            raise

    def discard(self, name: str) -> None:
        with contextlib.suppress(OSError):
            self.unlink(name)


def open_private_dir(path: Path, *, create: bool) -> PrivateDir | None:
    """Open `path` as a private directory; None if it is absent and `create` is false."""
    if create:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            os.mkdir(path, 0o777 if sys.platform == "win32" else 0o700)
        except FileExistsError:
            pass
        except OSError:
            raise ApprovalError("io") from None
    if sys.platform == "win32":
        try:
            st = os.lstat(path)
        except FileNotFoundError:
            return None
        except OSError:
            raise ApprovalError("directory") from None
        if _is_link(st) or not stat.S_ISDIR(st.st_mode):
            raise ApprovalError("directory")
        return PrivateDir(path, None, _ident(st))
    try:
        fd = os.open(path, os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW | _O_CLOEXEC)
    except FileNotFoundError:
        return None
    except OSError:
        raise ApprovalError("directory") from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISDIR(st.st_mode):
            raise ApprovalError("directory")
        _check_owner_and_mode(st)
    except BaseException:
        os.close(fd)
        raise
    return PrivateDir(path, fd, _ident(st))
