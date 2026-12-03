"""Backup rotation: the newest BACKUPS_KEPT backups of a target stay, nothing else (T-12)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from mailferret.registration import backup_file, merge_server
from mailferret.registration.files import BACKUPS_KEPT

START = datetime(2026, 1, 1, tzinfo=UTC)


def _backups(path: Path) -> list[str]:
    return sorted(p.name for p in path.parent.glob(f"{path.name}.*.bak"))


def _config(tmp_path: Path) -> Path:
    cfg = tmp_path / "c.json"
    cfg.write_text("{}")
    return cfg


def test_only_the_newest_backups_stay(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    taken = [
        backup_file(cfg, now=START + timedelta(seconds=i)).name for i in range(BACKUPS_KEPT + 3)
    ]
    assert _backups(cfg) == sorted(taken[-BACKUPS_KEPT:])


def test_backups_within_one_tick_are_capped_and_the_newest_stays(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    taken = [backup_file(cfg, now=START).name for _ in range(BACKUPS_KEPT + 2)]
    assert len(_backups(cfg)) == BACKUPS_KEPT
    assert taken[-1] in _backups(cfg)


def test_the_new_backup_stays_even_when_older_ones_sort_after_it(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    for i in range(BACKUPS_KEPT):
        backup_file(cfg, now=START + timedelta(days=10 + i))
    fresh = backup_file(cfg, now=START)
    assert fresh.name in _backups(cfg)
    assert len(_backups(cfg)) == BACKUPS_KEPT


def test_only_exactly_named_regular_backups_of_that_target_are_pruned(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    old = "20200101T000000000000Z"
    keepers = [
        tmp_path / f"other.json.{old}.bak",
        tmp_path / f"c.json.{old}.bak.keep",
        tmp_path / f"c.json.{old}.txt",
        tmp_path / "c.json.notastamp.bak",
        tmp_path / f"xc.json.{old}.bak",
        tmp_path / f"c.json.{old}.x.bak",
    ]
    for keeper in keepers:
        keeper.write_text("data")
    stale = tmp_path / f"c.json.{old}.bak"
    stale.write_text("old")
    (tmp_path / f"c.json.{old[:-1]}1Z.bak").mkdir()
    outside = tmp_path / "outside"
    outside.write_text("data")
    (tmp_path / f"c.json.{old[:-1]}2Z.bak").symlink_to(outside)
    for i in range(BACKUPS_KEPT + 2):
        backup_file(cfg, now=START + timedelta(seconds=i))
    assert not stale.exists()
    assert all(keeper.read_text() == "data" for keeper in keepers)
    assert (tmp_path / f"c.json.{old[:-1]}1Z.bak").is_dir()
    assert (tmp_path / f"c.json.{old[:-1]}2Z.bak").is_symlink()
    assert outside.read_text() == "data"
    new = [p for p in cfg.parent.glob("c.json.2026*.bak") if p.is_file()]
    assert len(new) == BACKUPS_KEPT


def test_a_prune_failure_keeps_the_new_backup_and_does_not_fail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _config(tmp_path)
    for i in range(BACKUPS_KEPT):
        backup_file(cfg, now=START + timedelta(seconds=i))
    tried: list[str] = []

    def refuse(self: Path, missing_ok: bool = False) -> None:
        tried.append(self.name)
        raise PermissionError

    monkeypatch.setattr(Path, "unlink", refuse)
    fresh = backup_file(cfg, now=START + timedelta(seconds=99))
    monkeypatch.undo()
    assert tried
    assert fresh.read_text() == "{}"
    assert fresh.name in _backups(cfg)
    assert len(_backups(cfg)) == BACKUPS_KEPT + 1


def test_an_uncertain_listing_keeps_every_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _config(tmp_path)
    for i in range(BACKUPS_KEPT):
        backup_file(cfg, now=START + timedelta(seconds=i))
    listed: list[Path] = []

    def broken(self: Path) -> Any:
        listed.append(self)
        raise PermissionError

    monkeypatch.setattr(Path, "iterdir", broken)
    fresh = backup_file(cfg, now=START + timedelta(seconds=99))
    monkeypatch.undo()
    assert listed == [tmp_path]
    assert fresh.name in _backups(cfg)
    assert len(_backups(cfg)) == BACKUPS_KEPT + 1


def test_repeated_merges_keep_the_last_backups(tmp_path: Path) -> None:
    cfg = tmp_path / "c.json"
    cfg.write_text(json.dumps({"mcpServers": {}}))
    for i in range(BACKUPS_KEPT + 2):
        entry = {"command": "/opt/x/uvx", "args": ["serve", str(i)]}
        merge_server(cfg, "mailferret", entry, replace=True)
    kept = _backups(cfg)
    assert len(kept) == BACKUPS_KEPT
    newest = max(kept)
    assert json.loads((tmp_path / newest).read_text())["mcpServers"]["mailferret"]["args"] == [
        "serve",
        str(BACKUPS_KEPT + 0),
    ]
