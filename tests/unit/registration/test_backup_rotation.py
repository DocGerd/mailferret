"""Backup rotation: the newest BACKUPS_KEPT backups of a target stay, nothing else (T-12)."""

from __future__ import annotations

import json
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from mailferret.limits import BACKUP_ATTEMPTS, BACKUPS_KEPT
from mailferret.registration import (
    ConcurrentModificationError,
    RegistrationError,
    backup_file,
    merge_server,
    prune_backups,
)
from mailferret.registration import desktop as desktop_module
from mailferret.registration import files as files_module
from mailferret.registration import launch as launch_module
from mailferret.registration.claude_code import register_claude_code
from mailferret.registration.desktop import write_launcher
from mailferret.registration.launch import install_constraints
from mailferret.registration.runtime import ProcessError, RunResult
from tests.unit.registration.support import (
    fake_claude,
    posix_only,
    services,
    tools_of,
    unprivileged,
)

START = datetime(2026, 1, 1, tzinfo=UTC)
OLD = "20200101T000000000000Z"


def _at(seconds: int) -> datetime:
    return START + timedelta(seconds=seconds)


def _take(cfg: Path, now: datetime) -> Path:
    backup = backup_file(cfg, now=now)
    prune_backups(cfg, keep=backup)
    return backup


def _names(path: Path) -> list[str]:
    return sorted(p.name for p in path.parent.glob(f"{path.name}.*.bak"))


def _config(tmp_path: Path) -> Path:
    cfg = tmp_path / "c.json"
    cfg.write_text("{}")
    return cfg


def _seed(cfg: Path) -> list[str]:
    for i in range(BACKUPS_KEPT):
        (cfg.parent / f"{cfg.name}.{OLD[:-7]}{i:06d}Z.bak").write_text("old")
    return _names(cfg)


def _racing(*args: object, **kw: object) -> None:
    raise ConcurrentModificationError("changed during update")


def _launcher(tmp_path: Path) -> Path:
    launcher = tmp_path / "data" / "launch.sh"
    launcher.parent.mkdir(mode=0o700)
    launcher.write_text("#!/bin/sh\nexec a\n")
    launcher.chmod(0o700)
    return launcher


def test_taking_a_backup_alone_prunes_nothing(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    for i in range(BACKUPS_KEPT + 2):
        backup_file(cfg, now=_at(i))
    assert len(_names(cfg)) == BACKUPS_KEPT + 2


def test_only_the_newest_backups_stay(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    taken = [_take(cfg, _at(i)).name for i in range(BACKUPS_KEPT + 3)]
    assert _names(cfg) == sorted(taken[-BACKUPS_KEPT:])


def test_backups_within_one_tick_are_capped_and_the_newest_stays(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    taken = [_take(cfg, START).name for _ in range(BACKUPS_KEPT + 2)]
    assert len(_names(cfg)) == BACKUPS_KEPT
    assert taken[-1] in _names(cfg)


def test_the_new_backup_stays_even_when_older_ones_sort_after_it(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    for i in range(BACKUPS_KEPT):
        _take(cfg, START + timedelta(days=10 + i))
    fresh = _take(cfg, START)
    assert fresh.name in _names(cfg)
    assert len(_names(cfg)) == BACKUPS_KEPT


@posix_only
def test_only_exactly_named_regular_backups_of_that_target_are_pruned(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    decoys = [
        f"other.json.{OLD}.bak",
        f"c.json.{OLD}.bak.keep",
        f"c.json.{OLD}.txt",
        "c.json.notastamp.bak",
        f"xc.json.{OLD}.bak",
        f"c.json.{OLD}.x.bak",
        f"c.json.{OLD}.0.bak",
        f"c.json.{OLD}.01.bak",
        f"c.json.{OLD}.{BACKUP_ATTEMPTS}.bak",
        f"c.json.{OLD}.{BACKUP_ATTEMPTS + 1}.bak",
        f"c.json.2020010{chr(0x660)}T000000000000Z.bak",
        f"c.json.{OLD}.{chr(0x661)}.bak",
    ]
    for name in decoys:
        (tmp_path / name).write_text("data")
    stale = tmp_path / f"c.json.{OLD}.bak"
    stale.write_text("old")
    stale_numbered = tmp_path / f"c.json.{OLD}.{BACKUP_ATTEMPTS - 1}.bak"
    stale_numbered.write_text("old")
    folder = tmp_path / "c.json.20200101T000000000001Z.bak"
    folder.mkdir()
    outside = tmp_path / "outside"
    outside.write_text("data")
    link = tmp_path / "c.json.20200101T000000000002Z.bak"
    link.symlink_to(outside)
    for i in range(BACKUPS_KEPT + 2):
        _take(cfg, _at(i))
    assert not stale.exists()
    assert not stale_numbered.exists()
    assert all((tmp_path / name).read_text() == "data" for name in decoys)
    assert folder.is_dir()
    assert link.is_symlink()
    assert outside.read_text() == "data"
    assert len([p for p in cfg.parent.glob("c.json.2026*.bak") if p.is_file()]) == BACKUPS_KEPT


def test_a_prune_failure_keeps_the_new_backup_and_does_not_fail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _config(tmp_path)
    for i in range(BACKUPS_KEPT):
        _take(cfg, _at(i))
    tried: list[str] = []

    def refuse(self: Path, missing_ok: bool = False) -> None:
        tried.append(self.name)
        raise PermissionError

    fresh = backup_file(cfg, now=_at(99))
    monkeypatch.setattr(Path, "unlink", refuse)
    prune_backups(cfg, keep=fresh)
    monkeypatch.undo()
    assert tried
    assert fresh.read_text() == "{}"
    assert len(_names(cfg)) == BACKUPS_KEPT + 1


def test_a_listing_that_fails_midway_removes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _config(tmp_path)
    for i in range(BACKUPS_KEPT + 2):
        backup_file(cfg, now=_at(i))
    fresh = backup_file(cfg, now=_at(99))
    before = _names(cfg)
    real = Path.iterdir
    yielded: list[str] = []

    def failing(self: Path) -> Iterator[Path]:
        for count, entry in enumerate(real(self)):
            yielded.append(entry.name)
            yield entry
            if count >= BACKUPS_KEPT + 1:
                raise PermissionError

    monkeypatch.setattr(Path, "iterdir", failing)
    prune_backups(cfg, keep=fresh)
    monkeypatch.undo()
    assert len(yielded) > BACKUPS_KEPT
    assert _names(cfg) == before


def test_repeated_merges_keep_the_last_backups(tmp_path: Path) -> None:
    cfg = tmp_path / "c.json"
    cfg.write_text(json.dumps({"mcpServers": {}}))
    for i in range(BACKUPS_KEPT + 2):
        entry = {"command": "/opt/x/uvx", "args": ["serve", str(i)]}
        merge_server(cfg, "mailferret", entry, replace=True, now=_at(i))
    assert len(_names(cfg)) == BACKUPS_KEPT
    newest = tmp_path / _names(cfg)[-1]
    assert json.loads(newest.read_text())["mcpServers"]["mailferret"]["args"] == [
        "serve",
        str(BACKUPS_KEPT),
    ]


def test_a_merge_that_fails_after_its_backup_removes_no_older_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = tmp_path / "c.json"
    cfg.write_text(json.dumps({"mcpServers": {}}))
    seeded = _seed(cfg)
    monkeypatch.setattr(files_module, "atomic_write_text", _racing)
    with pytest.raises(ConcurrentModificationError):
        merge_server(cfg, "mailferret", {"command": "/opt/x/uvx", "args": ["serve"]})
    monkeypatch.undo()
    assert set(seeded) <= set(_names(cfg))
    assert len(_names(cfg)) == BACKUPS_KEPT + 1


@posix_only
@pytest.mark.parametrize("exit_code", [1, 3])
def test_a_failed_claude_run_removes_no_older_backup(tmp_path: Path, exit_code: int) -> None:
    claude = fake_claude(tmp_path, add_exit=exit_code)
    scope_file = tmp_path / "home" / ".claude.json"
    scope_file.write_text("{}")
    seeded = _seed(scope_file)
    s = services(tmp_path, which=tools_of(uvx=tmp_path / "bin" / "uvx", claude=claude))
    for _ in range(4):
        with pytest.raises(RegistrationError, match="claude mcp add-json failed"):
            register_claude_code(s, scope="user")
    assert set(seeded) <= set(_names(scope_file))
    assert len(_names(scope_file)) == BACKUPS_KEPT + 4


@posix_only
def test_a_claude_run_that_does_not_finish_removes_no_older_backup(tmp_path: Path) -> None:
    claude = fake_claude(tmp_path)
    scope_file = tmp_path / "home" / ".claude.json"
    scope_file.write_text("{}")
    seeded = _seed(scope_file)
    calls: list[list[str]] = []

    def run(argv: Sequence[str], cwd: Path | None) -> RunResult:
        calls.append(list(argv))
        if argv[1:3] == ["mcp", "add-json"]:
            raise ProcessError("claude could not run: TimeoutExpired")
        return RunResult(0, "[]", "")

    s = services(tmp_path, which=tools_of(uvx=tmp_path / "bin" / "uvx", claude=claude), run=run)
    with pytest.raises(RegistrationError, match="did not finish"):
        register_claude_code(s, scope="user")
    assert any(call[1:3] == ["mcp", "add-json"] for call in calls)
    assert set(seeded) <= set(_names(scope_file))
    assert len(_names(scope_file)) == BACKUPS_KEPT + 1


@posix_only
def test_a_successful_claude_run_prunes_older_backups(tmp_path: Path) -> None:
    claude = fake_claude(tmp_path)
    scope_file = tmp_path / "home" / ".claude.json"
    scope_file.write_text("{}")
    seeded = _seed(scope_file)
    s = services(tmp_path, which=tools_of(uvx=tmp_path / "bin" / "uvx", claude=claude))
    out = register_claude_code(s, scope="user")
    assert any(line.startswith("Backup: ") for line in out)
    assert len(_names(scope_file)) == BACKUPS_KEPT
    assert seeded[0] not in _names(scope_file)


@unprivileged
def test_a_failed_launcher_write_removes_no_older_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    launcher = _launcher(tmp_path)
    seeded = _seed(launcher)
    monkeypatch.setattr(desktop_module, "atomic_write_text", _racing)
    with pytest.raises(ConcurrentModificationError):
        write_launcher(launcher, "#!/bin/sh\nexec b\n")
    monkeypatch.undo()
    assert set(seeded) <= set(_names(launcher))
    assert len(_names(launcher)) == BACKUPS_KEPT + 1


@unprivileged
def test_a_launcher_that_fails_its_check_after_the_write_removes_no_older_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    launcher = _launcher(tmp_path)
    seeded = _seed(launcher)
    checked: list[Path] = []

    def failing(path: Path, text: str) -> None:
        checked.append(path)
        raise RegistrationError("does not match what was written")

    monkeypatch.setattr(desktop_module, "_check_script", failing)
    with pytest.raises(RegistrationError, match="does not match"):
        write_launcher(launcher, "#!/bin/sh\nexec b\n")
    monkeypatch.undo()
    assert checked == [launcher]
    assert launcher.read_text() == "#!/bin/sh\nexec b\n"
    assert set(seeded) <= set(_names(launcher))
    assert len(_names(launcher)) == BACKUPS_KEPT + 1


@unprivileged
def test_a_successful_launcher_write_prunes_older_backups(tmp_path: Path) -> None:
    launcher = _launcher(tmp_path)
    seeded = _seed(launcher)
    assert write_launcher(launcher, "#!/bin/sh\nexec b\n") is not None
    assert len(_names(launcher)) == BACKUPS_KEPT
    assert seeded[0] not in _names(launcher)


@unprivileged
def test_a_failed_constraints_write_removes_no_older_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "constraints.txt"
    target.write_text("old\n")
    target.chmod(0o600)
    seeded = _seed(target)
    monkeypatch.setattr(launch_module, "atomic_write_text", _racing)
    with pytest.raises(ConcurrentModificationError):
        install_constraints(target)
    monkeypatch.undo()
    assert set(seeded) <= set(_names(target))
    assert len(_names(target)) == BACKUPS_KEPT + 1


@unprivileged
def test_a_successful_constraints_write_prunes_older_backups(tmp_path: Path) -> None:
    target = tmp_path / "constraints.txt"
    target.write_text("old\n")
    target.chmod(0o600)
    seeded = _seed(target)
    assert install_constraints(target) is not None
    assert len(_names(target)) == BACKUPS_KEPT
    assert seeded[0] not in _names(target)
