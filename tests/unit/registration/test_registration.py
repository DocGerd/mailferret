from __future__ import annotations

import json
import os
import re
import stat
import tracemalloc
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from mailferret.limits import REGISTER_ERROR_CHARS
from mailferret.registration import (
    ConcurrentModificationError,
    DuplicateEntryError,
    EntryState,
    RegistrationError,
    VerificationError,
    atomic_write_text,
    backup_file,
    claude_code_scope_file,
    desktop_candidates,
    entry_state,
    files,
    merge_server,
)
from mailferret.registration.files import _no_duplicate_keys
from tests.unit.content.timing import assert_costs_at_most
from tests.unit.registration.support import unprivileged

ENTRY: dict[str, Any] = {
    "command": "/opt/x/uvx",
    "args": ["--from", "mailferret", "serve"],
}
posix_only = pytest.mark.skipif(os.name != "posix", reason="POSIX modes")


def _write(path: Path, data: Any, mode: int = 0o640) -> None:
    path.write_text(json.dumps(data))
    path.chmod(mode)


def _backups(path: Path) -> list[Path]:
    return sorted(path.parent.glob(f"{path.name}.*.bak"))


def _temps(directory: Path) -> list[Path]:
    return [p for p in directory.iterdir() if p.suffix == ".tmp"]


def test_backup_taken_with_original_content_before_write(tmp_path: Path) -> None:
    cfg = tmp_path / "c.json"
    original = {"mcpServers": {"other": {"command": "x"}}}
    _write(cfg, original)
    backup = merge_server(cfg, "mailferret", ENTRY)
    assert backup is not None
    assert json.loads(backup.read_text()) == original
    if os.name == "posix":
        assert stat.S_IMODE(backup.stat().st_mode) == 0o600


def test_unknown_keys_and_other_servers_preserved(tmp_path: Path) -> None:
    cfg = tmp_path / "c.json"
    _write(cfg, {"theme": {"a": [1]}, "mcpServers": {"other": {"command": "x"}}})
    merge_server(cfg, "mailferret", ENTRY)
    out = json.loads(cfg.read_text())
    assert out["theme"] == {"a": [1]}
    assert out["mcpServers"] == {"other": {"command": "x"}, "mailferret": ENTRY}


@posix_only
def test_permissions_preserved(tmp_path: Path) -> None:
    cfg = tmp_path / "c.json"
    _write(cfg, {}, 0o640)
    merge_server(cfg, "mailferret", ENTRY)
    assert stat.S_IMODE(cfg.stat().st_mode) == 0o640


def test_missing_file_created_without_backup(tmp_path: Path) -> None:
    cfg = tmp_path / "sub" / "c.json"
    assert merge_server(cfg, "mailferret", ENTRY) is None
    assert json.loads(cfg.read_text()) == {"mcpServers": {"mailferret": ENTRY}}
    if os.name == "posix":
        assert stat.S_IMODE(cfg.stat().st_mode) == 0o600


@pytest.mark.parametrize("content", ["{not json", "[]", '{"mcpServers": []}'])
def test_invalid_existing_aborts_without_writing(tmp_path: Path, content: str) -> None:
    cfg = tmp_path / "c.json"
    cfg.write_text(content)
    with pytest.raises(RegistrationError):
        merge_server(cfg, "mailferret", ENTRY)
    assert cfg.read_text() == content
    assert _backups(cfg) == []


@posix_only
def test_read_only_file_refused(tmp_path: Path) -> None:
    cfg = tmp_path / "c.json"
    _write(cfg, {}, 0o444)
    with pytest.raises(RegistrationError):
        merge_server(cfg, "mailferret", ENTRY)
    assert json.loads(cfg.read_text()) == {}


def test_failed_replace_leaves_original_and_no_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = tmp_path / "c.json"
    _write(cfg, {"k": 1})

    def boom(src: object, dst: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        merge_server(cfg, "mailferret", ENTRY)
    assert json.loads(cfg.read_text()) == {"k": 1}
    assert _temps(tmp_path) == []


def test_concurrent_modification_detected(tmp_path: Path) -> None:
    cfg = tmp_path / "c.json"
    _write(cfg, {"k": 1})
    expect = cfg.stat()
    cfg.write_text(json.dumps({"k": 2, "extra": True}))
    with pytest.raises(ConcurrentModificationError):
        atomic_write_text(cfg, "{}", expect=expect)
    assert json.loads(cfg.read_text())["k"] == 2
    assert _temps(tmp_path) == []


def test_duplicate_identical_is_noop(tmp_path: Path) -> None:
    cfg = tmp_path / "c.json"
    _write(cfg, {"mcpServers": {"mailferret": {**ENTRY, "env": {"A": "1"}}}})
    assert merge_server(cfg, "mailferret", ENTRY) is None
    assert _backups(cfg) == []


def test_duplicate_different_refused_unless_replace(tmp_path: Path) -> None:
    cfg = tmp_path / "c.json"
    _write(cfg, {"mcpServers": {"mailferret": {"command": "old"}}})
    with pytest.raises(DuplicateEntryError):
        merge_server(cfg, "mailferret", ENTRY)
    assert _backups(cfg) == []
    assert merge_server(cfg, "mailferret", ENTRY, replace=True) is not None
    assert json.loads(cfg.read_text())["mcpServers"]["mailferret"] == ENTRY


def test_entry_state() -> None:
    assert entry_state({}, "m", ENTRY) is EntryState.ABSENT
    assert entry_state({"mcpServers": {"m": "s"}}, "m", ENTRY) is EntryState.DIFFERENT
    same = {"mcpServers": {"m": dict(ENTRY)}}
    assert entry_state(same, "m", ENTRY) is EntryState.IDENTICAL


@posix_only
def test_symlinked_config_keeps_link(tmp_path: Path) -> None:
    real = tmp_path / "real.json"
    _write(real, {})
    link = tmp_path / "link.json"
    link.symlink_to(real)
    merge_server(link, "mailferret", ENTRY)
    assert link.is_symlink()
    assert "mailferret" in json.loads(real.read_text())["mcpServers"]


def test_backup_names_do_not_collide(tmp_path: Path) -> None:
    cfg = tmp_path / "c.json"
    cfg.write_text("{}")
    backup_file(cfg)
    backup_file(cfg)
    assert len(_backups(cfg)) == 2


def test_backup_names_do_not_collide_within_one_clock_tick(tmp_path: Path) -> None:
    cfg = tmp_path / "c.json"
    cfg.write_text("{}")
    tick = datetime(2026, 1, 1, tzinfo=UTC)
    names = {backup_file(cfg, now=tick).name for _ in range(3)}
    assert len(names) == 3
    assert len(_backups(cfg)) == 3


def test_claude_code_scope_files(tmp_path: Path) -> None:
    home, cwd = tmp_path / "h", tmp_path / "p"
    assert claude_code_scope_file("user", home, cwd) == home / ".claude.json"
    assert claude_code_scope_file("local", home, cwd) == home / ".claude.json"
    assert claude_code_scope_file("project", home, cwd) == cwd / ".mcp.json"


def test_desktop_candidates_linux_and_windows(tmp_path: Path) -> None:
    cfg = tmp_path / ".config" / "Claude" / "claude_desktop_config.json"
    cfg.parent.mkdir(parents=True)
    cfg.write_text("{}")
    assert [c.path for c in desktop_candidates("linux", {}, tmp_path)] == [cfg]
    assert desktop_candidates("win32", {}, tmp_path) == []

    appdata = tmp_path / "AppData"
    win = appdata / "Claude" / "claude_desktop_config.json"
    win.parent.mkdir(parents=True)
    win.write_text("{}")
    pkg = tmp_path / "Local" / "Packages" / "Claude_abc123"
    pkg.mkdir(parents=True)
    env = {"APPDATA": str(appdata), "LOCALAPPDATA": str(tmp_path / "Local")}
    got = desktop_candidates("win32", env, tmp_path)
    assert [(c.path, c.kind) for c in got] == [(win, "regular"), (pkg, "msix")]


def test_desktop_candidates_wsl_reads_windows_side_only(tmp_path: Path) -> None:
    mount = tmp_path / "mnt"
    alice = mount / "c" / "Users" / "alice" / "AppData"
    cfg = alice / "Roaming" / "Claude" / "claude_desktop_config.json"
    cfg.parent.mkdir(parents=True)
    cfg.write_text("{}")
    pkg = alice / "Local" / "Packages" / "Claude_abc123"
    pkg.mkdir(parents=True)
    (mount / "d" / "Users" / "bob").mkdir(parents=True)
    (mount / "wsl").mkdir()
    linux = tmp_path / "home" / ".config" / "Claude" / "claude_desktop_config.json"
    linux.parent.mkdir(parents=True)
    linux.write_text("{}")

    env = {"WSL_DISTRO_NAME": "Distro"}
    got = desktop_candidates("linux", env, tmp_path / "home", wsl_mount=mount)
    assert [(c.path, c.kind) for c in got] == [(cfg, "regular"), (pkg, "msix")]
    plain = desktop_candidates("linux", {}, tmp_path / "home", wsl_mount=mount)
    assert [c.path for c in plain] == [linux]


@posix_only
@pytest.mark.skipif(os.name == "posix" and os.geteuid() == 0, reason="root ignores modes")
def test_desktop_candidates_wsl_skips_unreadable_profile(tmp_path: Path) -> None:
    users = tmp_path / "mnt" / "c" / "Users"
    good = users / "alice" / "AppData" / "Roaming" / "Claude" / "claude_desktop_config.json"
    good.parent.mkdir(parents=True)
    good.write_text("{}")
    locked = users / "bob"
    (locked / "AppData").mkdir(parents=True)
    locked.chmod(0)
    try:
        env = {"WSL_DISTRO_NAME": "Distro"}
        got = desktop_candidates("linux", env, tmp_path, wsl_mount=tmp_path / "mnt")
    finally:
        locked.chmod(0o700)
    assert [c.path for c in got] == [good]


def test_desktop_candidates_wsl_without_mount(tmp_path: Path) -> None:
    env = {"WSL_DISTRO_NAME": "Distro"}
    assert desktop_candidates("linux", env, tmp_path, wsl_mount=tmp_path / "none") == []


def test_merge_server_detects_modification_between_read_and_replace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = tmp_path / "c.json"
    _write(cfg, {"k": 1})
    other = json.dumps({"k": 2, "written_by_someone_else": True})
    real_backup = files.backup_file

    def racing_backup(path: Path, **kw: Any) -> Path:
        path.write_text(other)
        return real_backup(path, **kw)

    monkeypatch.setattr(files, "backup_file", racing_backup)
    with pytest.raises(ConcurrentModificationError):
        merge_server(cfg, "mailferret", ENTRY)
    assert cfg.read_text() == other
    assert _temps(tmp_path) == []


def _write_other_entry(monkeypatch: pytest.MonkeyPatch) -> None:
    real = files.atomic_write_text

    def wrong(path: Path, text: str, **kw: Any) -> None:
        real(path, json.dumps({"mcpServers": {}}), **kw)

    monkeypatch.setattr(files, "atomic_write_text", wrong)


def test_verification_failure_after_replace_carries_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = tmp_path / "c.json"
    _write(cfg, {"k": 1})
    _write_other_entry(monkeypatch)
    with pytest.raises(VerificationError) as info:
        merge_server(cfg, "mailferret", ENTRY)
    assert not isinstance(info.value, RegistrationError)
    assert info.value.backup is not None
    assert json.loads(info.value.backup.read_text()) == {"k": 1}
    assert info.value.path == cfg


def test_verification_failure_on_create_has_no_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = tmp_path / "c.json"
    _write_other_entry(monkeypatch)
    with pytest.raises(VerificationError) as info:
        merge_server(cfg, "mailferret", ENTRY)
    assert info.value.backup is None


def test_verification_failure_when_rewritten_file_is_unparseable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = tmp_path / "c.json"
    real = files.atomic_write_text

    def garbage(path: Path, text: str, **kw: Any) -> None:
        real(path, "{not json", **kw)

    monkeypatch.setattr(files, "atomic_write_text", garbage)
    with pytest.raises(VerificationError):
        merge_server(cfg, "mailferret", ENTRY)


@posix_only
def test_foreign_owner_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = tmp_path / "c.json"
    _write(cfg, {})
    owner = cfg.stat().st_uid
    monkeypatch.setattr(os, "geteuid", lambda: owner + 1)
    with pytest.raises(RegistrationError):
        merge_server(cfg, "mailferret", ENTRY)
    assert json.loads(cfg.read_text()) == {}
    assert _backups(cfg) == []


@posix_only
def test_no_effective_write_access_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = tmp_path / "c.json"
    _write(cfg, {})
    monkeypatch.setattr(os, "access", lambda *a, **k: False)
    with pytest.raises(RegistrationError):
        merge_server(cfg, "mailferret", ENTRY)
    assert json.loads(cfg.read_text()) == {}


def test_create_never_overwrites_file_that_appears(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = tmp_path / "c.json"
    real_link = os.link

    def racing_link(src: Any, dst: Any, **kw: Any) -> None:
        Path(dst).write_text('{"theirs": true}')
        real_link(src, dst, **kw)

    monkeypatch.setattr(os, "link", racing_link)
    with pytest.raises(ConcurrentModificationError):
        merge_server(cfg, "mailferret", ENTRY)
    assert cfg.read_text() == '{"theirs": true}'
    assert _temps(tmp_path) == []


def test_create_without_hard_links_still_never_overwrites(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_link(src: object, dst: object) -> None:
        raise PermissionError("no hard links")

    monkeypatch.setattr(os, "link", no_link)
    cfg = tmp_path / "c.json"
    assert merge_server(cfg, "mailferret", ENTRY) is None
    assert json.loads(cfg.read_text()) == {"mcpServers": {"mailferret": ENTRY}}
    assert _temps(tmp_path) == []

    other = tmp_path / "d.json"
    other.write_text("keep")
    with pytest.raises(ConcurrentModificationError):
        atomic_write_text(other, "{}", exclusive=True)
    assert other.read_text() == "keep"
    assert _temps(tmp_path) == []


@pytest.mark.parametrize("command", ["uvx", "./uvx", "", None, 3, "C:uvx"])
def test_relative_command_refused(tmp_path: Path, command: object) -> None:
    cfg = tmp_path / "c.json"
    with pytest.raises(RegistrationError):
        merge_server(cfg, "mailferret", {"command": command, "args": []})
    assert not cfg.exists()
    assert _temps(tmp_path) == []


def test_windows_absolute_command_accepted(tmp_path: Path) -> None:
    cfg = tmp_path / "c.json"
    entry = {"command": "C:\\Windows\\System32\\wsl.exe", "args": ["--exec", "/x"]}
    merge_server(cfg, "mailferret", entry)
    assert json.loads(cfg.read_text())["mcpServers"]["mailferret"] == entry


def test_backup_names_exhausted_is_a_registration_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = tmp_path / "c.json"
    cfg.write_text("{}")
    monkeypatch.setattr(files, "BACKUP_ATTEMPTS", 2)
    stamp = datetime(2030, 1, 1, tzinfo=UTC)
    backup_file(cfg, now=stamp)
    backup_file(cfg, now=stamp)
    with pytest.raises(RegistrationError, match="no free backup name"):
        backup_file(cfg, now=stamp)
    assert len(_backups(cfg)) == 2


def test_backup_of_a_directory_is_a_registration_error(tmp_path: Path) -> None:
    folder = tmp_path / "c.json"
    folder.mkdir()
    with pytest.raises(RegistrationError, match="cannot back up"):
        backup_file(folder)
    assert _backups(folder) == []


@unprivileged
def test_backup_of_an_unreadable_file_is_a_registration_error(tmp_path: Path) -> None:
    cfg = tmp_path / "c.json"
    cfg.write_text("{}")
    cfg.chmod(0)
    with pytest.raises(RegistrationError, match="cannot back up"):
        backup_file(cfg)
    assert _backups(cfg) == []


def test_a_failed_copy_leaves_no_partial_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = tmp_path / "c.json"
    cfg.write_text("{}")

    def boom(*_a: object, **_k: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(files.shutil, "copyfileobj", boom)
    with pytest.raises(RegistrationError, match="cannot back up"):
        backup_file(cfg)
    assert _backups(cfg) == []


def test_a_deeply_nested_config_is_a_registration_error_and_stays_unchanged(
    tmp_path: Path,
) -> None:
    cfg = tmp_path / "c.json"
    deep = "[" * 200_000
    cfg.write_text(deep)
    with pytest.raises(RegistrationError, match="not readable JSON"):
        merge_server(cfg, "mailferret", ENTRY)
    assert cfg.read_text() == deep
    assert _backups(cfg) == []


def test_an_entry_with_an_env_key_is_refused_by_merge_and_preflight(tmp_path: Path) -> None:
    entry = {**ENTRY, "env": {"TOKEN": "x"}}
    existing = tmp_path / "a.json"
    _write(existing, {"mcpServers": {}})
    before = existing.read_text()
    for path in (existing, tmp_path / "new.json"):
        with pytest.raises(RegistrationError, match="env"):
            merge_server(path, "mailferret", entry)
        with pytest.raises(RegistrationError, match="env"):
            files.preflight_server(path, "mailferret", entry)
    assert existing.read_text() == before
    assert not (tmp_path / "new.json").exists()


@pytest.mark.parametrize(
    "text",
    [
        '{"mcpServers": {}, "mcpServers": {"a": {}}}',
        '{"mcpServers": {"a": {"command": "x", "command": "y"}}}',
        '{"other": [{"k": 1, "k": 2}], "mcpServers": {}}',
    ],
)
def test_duplicate_json_keys_at_any_depth_are_refused_and_the_file_kept(
    tmp_path: Path, text: str
) -> None:
    path = tmp_path / "a.json"
    path.write_text(text)
    with pytest.raises(RegistrationError, match="duplicate key"):
        merge_server(path, "mailferret", ENTRY, replace=True)
    assert path.read_text() == text
    assert not _backups(path)


@posix_only
def test_the_parent_directory_is_fsynced_after_replace_and_exclusive_create(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dirs: list[int] = []
    real = os.fsync

    def spy_fsync(fd: int) -> None:
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            dirs.append(fd)
        real(fd)

    monkeypatch.setattr(os, "fsync", spy_fsync)
    target = tmp_path / "x.json"
    atomic_write_text(target, "1", exclusive=True)
    assert len(dirs) == 1
    atomic_write_text(target, "2")
    assert len(dirs) == 2


@posix_only
def test_a_directory_fsync_failure_does_not_fail_a_completed_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = os.fsync

    def failing(fd: int) -> None:
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            raise OSError("no")
        real(fd)

    monkeypatch.setattr(os, "fsync", failing)
    target = tmp_path / "x.json"
    atomic_write_text(target, "1", exclusive=True)
    atomic_write_text(target, "2")
    assert target.read_text() == "2"


@posix_only
def test_the_exclusive_create_fallback_fsyncs_the_directory_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_link(*_: Any, **__: Any) -> None:
        raise PermissionError("no hard links")

    dirs: list[int] = []
    real = os.fsync

    def spy_fsync(fd: int) -> None:
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            dirs.append(fd)
        real(fd)

    monkeypatch.setattr(os, "link", no_link)
    monkeypatch.setattr(os, "fsync", spy_fsync)
    target = tmp_path / "x.json"
    atomic_write_text(target, "1", exclusive=True)
    assert target.read_text() == "1"
    assert len(dirs) == 1


def test_a_duplicate_key_in_the_error_is_cut(tmp_path: Path) -> None:
    key = "k" * (REGISTER_ERROR_CHARS * 10)
    path = tmp_path / "a.json"
    path.write_text(f'{{"{key}": 1, "{key}": 2}}')
    with pytest.raises(RegistrationError) as caught:
        merge_server(path, "mailferret", ENTRY, replace=True)
    message = str(caught.value)
    assert "duplicate key" in message
    assert "k" * REGISTER_ERROR_CHARS in message
    assert "k" * (REGISTER_ERROR_CHARS + 1) not in message


def _duplicate_key_message(tmp_path: Path, key: str) -> str:
    path = tmp_path / "a.json"
    path.write_text(f'{{"{key}": 1, "{key}": 2}}')
    with pytest.raises(RegistrationError) as caught:
        merge_server(path, "mailferret", ENTRY, replace=True)
    return str(caught.value)


@pytest.mark.parametrize(
    ("unit", "pattern"),
    [
        ("\\u0000", r"(?:\\x00)*"),
        ("\\u200b", r"(?:\\u200b)*"),
        ("\\u202e", r"(?:\\u202e)*"),
        ("\\\\", r"(?:\\\\)*"),
    ],
)
def test_an_escaped_duplicate_key_is_cut_after_escaping_between_units(
    tmp_path: Path, unit: str, pattern: str
) -> None:
    key = "a" + unit * REGISTER_ERROR_CHARS
    message = _duplicate_key_message(tmp_path, key)
    assert message.startswith("a.json: duplicate key '")
    shown = message.removeprefix("a.json: duplicate key '").removesuffix("'")
    assert len(shown) <= REGISTER_ERROR_CHARS
    assert re.fullmatch("a" + pattern, shown)
    assert len(shown) > REGISTER_ERROR_CHARS - 8


def test_a_huge_duplicate_key_costs_no_more_than_reading_it(tmp_path: Path) -> None:
    path = tmp_path / "a.json"
    key = "\\u0000" * 400_000
    path.write_text(f'{{"{key}": 1, "{key}": 2}}')
    text = path.read_text()

    def merge() -> None:
        with pytest.raises(RegistrationError, match="duplicate key"):
            merge_server(path, "mailferret", ENTRY, replace=True)

    assert_costs_at_most(merge, lambda: json.loads(text), factor=10)


def test_a_huge_duplicate_key_is_cut_before_it_is_escaped() -> None:
    key = chr(0x200B) * 300_000
    tracemalloc.start()
    try:
        with pytest.raises(RegistrationError, match="duplicate key"):
            _no_duplicate_keys([(key, 1), (key, 2)])
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < len(key)


@posix_only
def test_a_backup_is_fsynced_with_its_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = tmp_path / "c.json"
    _write(cfg, {"a": 1})
    synced: list[tuple[bool, int]] = []
    real = os.fsync

    def spy_fsync(fd: int) -> None:
        is_dir = stat.S_ISDIR(os.fstat(fd).st_mode)
        synced.append((is_dir, 0 if is_dir else os.fstat(fd).st_size))
        real(fd)

    monkeypatch.setattr(os, "fsync", spy_fsync)
    backup = backup_file(cfg)
    assert synced == [(False, backup.stat().st_size), (True, 0)]
    assert backup.stat().st_size > 0
