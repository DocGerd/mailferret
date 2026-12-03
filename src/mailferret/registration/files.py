"""Backup, atomic write and duplicate detection for client config files (T-12)."""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import sys
import tempfile
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Final

from mailferret.limits import BACKUP_ATTEMPTS, BACKUPS_KEPT, REGISTER_ERROR_CHARS

_PRIVATE_MODE = 0o600
_STAMP_FORMAT: Final = "%Y%m%dT%H%M%S%fZ"
_STAMP: Final = r"([0-9]{8}T[0-9]{12}Z)(?:\.([1-9][0-9]*))?"


class RegistrationError(Exception):
    """The config cannot be safely modified; the config file was not changed."""


class ConcurrentModificationError(RegistrationError):
    """The file changed between reading and replacing it."""


class DuplicateEntryError(RegistrationError):
    """A different entry of that name already exists."""


class VerificationError(Exception):
    """The file was replaced but did not re-parse as written.

    Deliberately not a RegistrationError: the config has changed. `backup` is the
    pre-write copy to restore from, or None when the file was newly created.
    """

    def __init__(self, message: str, *, path: Path, backup: Path | None) -> None:
        super().__init__(message)
        self.path = path
        self.backup = backup


class EntryState(Enum):
    ABSENT = "absent"
    IDENTICAL = "identical"
    DIFFERENT = "different"


def entry_state(config: dict[str, Any], name: str, entry: dict[str, Any]) -> EntryState:
    """Compare an existing server entry with `entry`; `env` is ignored (A§9.5)."""
    servers = config.get("mcpServers")
    if not isinstance(servers, dict) or name not in servers:
        return EntryState.ABSENT
    current = servers[name]
    if not isinstance(current, dict):
        return EntryState.DIFFERENT

    def key(e: dict[str, Any]) -> tuple[Any, Any]:
        return e.get("command"), e.get("args", [])

    return EntryState.IDENTICAL if key(current) == key(entry) else EntryState.DIFFERENT


def _create_backup(path: Path, stamp: str) -> tuple[Path, int]:
    for attempt in range(BACKUP_ATTEMPTS):
        suffix = f".{attempt}" if attempt else ""
        target = path.with_name(f"{path.name}.{stamp}{suffix}.bak")
        try:
            return target, os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, _PRIVATE_MODE)
        except FileExistsError:
            continue
    raise RegistrationError(f"no free backup name for {path.name}")


def backup_file(path: Path, *, now: datetime | None = None) -> Path:
    """Copy `path` to a timestamped sibling with mode 0600 (POSIX)."""
    stamp = (now or datetime.now(UTC)).strftime(_STAMP_FORMAT)
    target: Path | None = None
    try:
        with path.open("rb") as src:
            target, fd = _create_backup(path, stamp)
            with os.fdopen(fd, "wb") as dst:
                shutil.copyfileobj(src, dst)
                dst.flush()
                os.fsync(dst.fileno())
        if os.name == "posix":
            target.chmod(_PRIVATE_MODE)
        _fsync_dir(path.parent)
    except OSError as exc:
        if target is not None:
            target.unlink(missing_ok=True)
        raise RegistrationError(f"cannot back up {path.name}: {type(exc).__name__}") from None
    return target


def prune_backups(path: Path, *, keep: Path) -> None:
    """Delete the oldest backups of `path` beyond BACKUPS_KEPT; never `keep`, never on doubt.

    Call it only once the write the backup guards has succeeded. Only names that
    `_create_backup` writes are considered, and only regular files.
    """
    pattern = re.compile(rf"{re.escape(path.name)}\.{_STAMP}\.bak", re.ASCII)
    found: list[tuple[str, int, Path]] = []
    try:
        for entry in path.parent.iterdir():
            match = pattern.fullmatch(entry.name)
            if match is None or entry == keep:
                continue
            if match.group(2) is not None and int(match.group(2)) >= BACKUP_ATTEMPTS:
                continue
            if entry.is_symlink() or not entry.is_file():
                continue
            found.append((match.group(1), int(match.group(2) or 0), entry))
    except OSError:
        return
    found.sort()
    for _, _, stale in found[: max(0, len(found) - (BACKUPS_KEPT - 1))]:
        try:
            stale.unlink()
        except OSError:
            continue


def _fsync_dir(directory: Path) -> None:
    """Make a completed create/rename durable; best-effort, never hides the write."""
    if sys.platform == "win32":
        return
    try:
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _write_fd(fd: int, text: str) -> None:
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())


def _install_new(tmp: Path, path: Path, text: str, mode: int) -> None:
    appeared = ConcurrentModificationError(f"{path.name} appeared during update")
    try:
        os.link(tmp, path)
    except FileExistsError:
        raise appeared from None
    except OSError:
        pass
    else:
        _fsync_dir(path.parent)
        return
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    except FileExistsError:
        raise appeared from None
    _write_fd(fd, text)
    if os.name == "posix":
        path.chmod(mode)
    _fsync_dir(path.parent)


def atomic_write_text(
    path: Path,
    text: str,
    *,
    mode: int = _PRIVATE_MODE,
    expect: os.stat_result | None = None,
    exclusive: bool = False,
) -> None:
    """Write via a same-directory temp file and `os.replace`.

    With `expect`, the file's mtime and size must still match before replacing.
    With `exclusive`, an existing file is never overwritten: the temp file is
    hard-linked into place and EEXIST raises ConcurrentModificationError. Where
    hard links are unavailable it falls back to an `O_EXCL` create, which keeps
    the no-overwrite guarantee but is not atomic for concurrent readers.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        _write_fd(fd, text)
        if os.name == "posix":
            tmp.chmod(mode)
        if exclusive:
            _install_new(tmp, path, text, mode)
            return
        if expect is not None:
            now = path.stat()
            if (now.st_mtime_ns, now.st_size) != (expect.st_mtime_ns, expect.st_size):
                raise ConcurrentModificationError(f"{path.name} changed during update")
        os.replace(tmp, path)
        _fsync_dir(path.parent)
    finally:
        tmp.unlink(missing_ok=True)


_ESCAPE_UNIT: Final = re.compile(r"\\(?:x[0-9a-f]{2}|u[0-9a-f]{4}|U[0-9a-f]{8}|.)|.", re.DOTALL)


def _cut_repr(text: str) -> str:
    """`repr(text)` cut to REGISTER_ERROR_CHARS escaped characters, between escape units."""
    shown = repr(text[:REGISTER_ERROR_CHARS])
    quote, body = shown[0], shown[1:-1]
    cut = ""
    for match in _ESCAPE_UNIT.finditer(body):
        unit = match.group()
        if len(cut) + len(unit) > REGISTER_ERROR_CHARS:
            break
        cut += unit
    return f"{quote}{cut}{quote}"


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise RegistrationError(f"duplicate key {_cut_repr(key)}")
        result[key] = value
    return result


def _load(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_no_duplicate_keys)
    except RegistrationError as exc:
        raise RegistrationError(f"{path.name}: {exc}") from None
    except (OSError, ValueError, RecursionError) as exc:
        raise RegistrationError(f"{path.name} is not readable JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise RegistrationError(f"{path.name}: top level is not an object")
    servers = data.get("mcpServers")
    if servers is not None and not isinstance(servers, dict):
        raise RegistrationError(f"{path.name}: mcpServers is not an object")
    return data


def _verify(path: Path, name: str, entry: dict[str, Any], backup: Path | None) -> None:
    try:
        written = _load(path).get("mcpServers", {}).get(name)
    except RegistrationError as exc:
        raise VerificationError(str(exc), path=path, backup=backup) from exc
    if written != entry:
        raise VerificationError(
            f"{path.name} did not re-parse as written", path=path, backup=backup
        )


def _is_absolute(command: object) -> bool:
    return isinstance(command, str) and (
        PurePosixPath(command).is_absolute() or PureWindowsPath(command).is_absolute()
    )


def _checked(
    path: Path, before: os.stat_result, name: str, entry: dict[str, Any], replace: bool
) -> dict[str, Any]:
    if sys.platform != "win32" and (
        not before.st_mode & stat.S_IWUSR
        or before.st_uid != os.geteuid()
        or not os.access(path, os.W_OK)
    ):
        raise RegistrationError(f"{path.name} is read-only or not owned by this user")
    config = _load(path)
    if entry_state(config, name, entry) is EntryState.DIFFERENT and not replace:
        raise DuplicateEntryError(f"{name!r} already exists in {path.name}")
    return config


def _refuse_env(entry: dict[str, Any]) -> None:
    if "env" in entry:
        raise RegistrationError("entry must not carry an env key (no secrets in client configs)")


def preflight_server(
    path: Path, name: str, entry: dict[str, Any], *, replace: bool = False
) -> None:
    """The refusals `merge_server` would raise, without writing anything."""
    _refuse_env(entry)
    path = Path(os.path.realpath(path))
    if path.exists():
        _checked(path, path.stat(), name, entry, replace)


def merge_server(
    path: Path,
    name: str,
    entry: dict[str, Any],
    *,
    replace: bool = False,
    now: datetime | None = None,
) -> Path | None:
    """Add `entry` under `mcpServers[name]`, touching nothing else.

    `entry["command"]` must be an absolute path (POSIX or Windows form).
    Returns the backup path, or None when the file did not exist or the entry
    was already identical (nothing written). A different existing entry raises
    DuplicateEntryError unless `replace`. RegistrationError means the file is
    unchanged; VerificationError means it was replaced and carries the backup.
    """
    _refuse_env(entry)
    if not _is_absolute(entry.get("command")):
        raise RegistrationError("entry command must be an absolute path")
    path = Path(os.path.realpath(path))
    if not path.exists():
        text = json.dumps({"mcpServers": {name: entry}}, indent=2) + "\n"
        atomic_write_text(path, text, exclusive=True)
        _verify(path, name, entry, None)
        return None

    before = path.stat()
    config = _checked(path, before, name, entry, replace)
    if entry_state(config, name, entry) is EntryState.IDENTICAL:
        return None

    config.setdefault("mcpServers", {})[name] = entry
    text = json.dumps(config, indent=2, ensure_ascii=False) + "\n"
    backup = backup_file(path, now=now)
    atomic_write_text(path, text, mode=stat.S_IMODE(before.st_mode), expect=before)
    _verify(path, name, entry, backup)
    prune_backups(path, keep=backup)
    return backup
