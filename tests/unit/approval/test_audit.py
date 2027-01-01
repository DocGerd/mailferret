from __future__ import annotations

import dataclasses
import json
import os
import re
import stat
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from mailferret.approval import ApprovalError, AuditLog, AuditRecord, escape_folder
from mailferret.approval import audit as audit_module
from mailferret.approval._fs import PrivateDir
from mailferret.limits import (
    MAX_AUDIT_FILE_BYTES,
    MAX_AUDIT_KIND_BYTES,
    MAX_CREATE_FOLDER_LEVELS,
    MAX_FOLDER_NAME_BYTES,
    WRITE_MAX_MESSAGES_CEILING,
    WRITE_MAX_RENAME_FOLDERS_CEILING,
)
from tests.unit.approval.helpers import ID_A, ID_B, Clock, link_directory, posix_only

MIB = 1024 * 1024
MAX_RENAME_STEPS = 1 + 2 * WRITE_MAX_RENAME_FOLDERS_CEILING


def reason_of(call: object) -> str:
    assert callable(call)
    with pytest.raises(ApprovalError) as info:
        call()
    return info.value.reason


def record(event: str = "proposed", **changes: object) -> AuditRecord:
    fields: dict[str, object] = {
        "event": event,
        "id": ID_A,
        "account": "main",
        "operation": "move",
    }
    if event == "result":
        fields["outcome"] = "done"
    fields.update(changes)
    return AuditRecord(**fields)  # type: ignore[arg-type]


def files(directory: Path, kind: str) -> list[Path]:
    return sorted(p for p in directory.iterdir() if p.name.startswith(kind + "."))


def lines(path: Path) -> list[dict[str, object]]:
    return [json.loads(line) for line in path.read_text(encoding="ascii").splitlines()]


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def audit_dir(tmp_path: Path) -> Path:
    return tmp_path / "data" / "audit"


@pytest.fixture
def log(audit_dir: Path, clock: Clock) -> AuditLog:
    return AuditLog(audit_dir, clock=clock)


@pytest.fixture(autouse=True)
def close_logs(monkeypatch: pytest.MonkeyPatch) -> object:
    opened: list[AuditLog] = []
    original = AuditLog.__init__

    def tracking(self: AuditLog, *args: object, **kwargs: object) -> None:
        original(self, *args, **kwargs)  # type: ignore[arg-type]
        opened.append(self)

    monkeypatch.setattr(AuditLog, "__init__", tracking)
    yield
    for instance in opened:
        instance.close()


def test_a_line_has_only_allowlisted_fields(log: AuditLog, audit_dir: Path, clock: Clock) -> None:
    full = record(
        "result",
        folders=("INBOX", "Archive/2026"),
        uidvalidity=7,
        uids=(1, 2, 3),
        count=3,
        method="uid_move",
        outcome="done",
        steps=("recheck", "apply"),
        error_code="ok",
        special_use="archive",
        target="Archive/2027",
    )
    log.append(full)
    (path,) = files(audit_dir, "commits")
    (line,) = lines(path)
    assert set(line) == set(audit_module.AUDIT_FIELDS)
    assert line["time"] == "2027-01-15T08:00:00Z"
    assert line["folders"] == ["INBOX", "Archive/2026"]
    assert line["uids"] == [1, 2, 3]
    assert line["target"] == "Archive/2027"


def test_the_record_type_has_no_field_outside_the_allowlist() -> None:
    names = {f.name for f in dataclasses.fields(AuditRecord)}
    assert names | {"time"} == set(audit_module.AUDIT_FIELDS)


def test_only_set_fields_are_written(log: AuditLog, audit_dir: Path) -> None:
    log.append(record("proposed"))
    (line,) = lines(files(audit_dir, "proposals")[0])
    assert set(line) == {"time", "event", "id", "account", "operation"}


@pytest.mark.parametrize(
    "folder",
    [
        "INBOX\nstarted",
        'a"b',
        "back\\slash",
        "T\u00e4st",
        "\U0001f600",
        "\u202eevil",
        "tab\tname",
        "nul\0",
        "\ud800",
        "\x7f",
    ],
)
def test_folder_names_are_ascii_escaped_on_one_line(
    log: AuditLog, audit_dir: Path, folder: str
) -> None:
    log.append(record("proposed", folders=(folder,), target=folder))
    raw = files(audit_dir, "proposals")[0].read_bytes()
    assert raw.isascii()
    assert raw.count(b"\n") == 1
    (line,) = lines(files(audit_dir, "proposals")[0])
    shown = line["folders"]
    assert isinstance(shown, list)
    assert shown == [escape_folder(folder)]
    assert line["target"] == escape_folder(folder)
    assert all(0x20 <= ord(c) < 0x7F for c in shown[0])


def test_the_escape_is_unambiguous() -> None:
    assert escape_folder("a\\x41") != escape_folder("aA")
    assert escape_folder("\\") == "\\\\"
    assert escape_folder("\u00e9") == "\\xe9"
    assert escape_folder("\u20ac") == "\\u20ac"
    assert escape_folder("\U0001f600") == "\\U0001f600"


@pytest.mark.parametrize(
    "changes",
    [
        {"account": "Main"},
        {"account": "a b"},
        {"account": "x" * 33},
        {"account": "main\n"},
        {"operation": "move it"},
        {"operation": ""},
        {"id": "short"},
        {"id": ID_A + "\n"},
        {"method": "free text with spaces"},
        {"method": "x" * 65},
        {"outcome": "Done"},
        {"error_code": "a\nb"},
        {"special_use": "Sent"},
        {"special_use": "a b"},
        {"steps": ("ok", "has space")},
        {"steps": ("a",) * (MAX_RENAME_STEPS + 1)},
        {"folders": ("f",) * (WRITE_MAX_RENAME_FOLDERS_CEILING + 1)},
        {"target": "x" * (MAX_FOLDER_NAME_BYTES + 1)},
        {"target": "\u00e9" * (MAX_FOLDER_NAME_BYTES // 2 + 1)},
        {"target": 1},
        {"folders": ("x" * (MAX_FOLDER_NAME_BYTES + 1),)},
        {"folders": (1,)},
        {"uidvalidity": -1},
        {"uidvalidity": 2**32},
        {"uidvalidity": True},
        {"uids": (0, 2**32)},
        {"uids": tuple(range(WRITE_MAX_MESSAGES_CEILING + 1))},
        {"uids": ("1",)},
        {"count": -1},
        {"count": max(WRITE_MAX_MESSAGES_CEILING, WRITE_MAX_RENAME_FOLDERS_CEILING) + 1},
        {"count": 1.5},
    ],
)
def test_a_value_outside_its_pattern_is_refused(changes: dict[str, object]) -> None:
    assert reason_of(lambda: record("proposed", **changes)) in {"invalid_record", "invalid_id"}


def test_the_bounds_are_inclusive() -> None:
    record(
        "proposed",
        uids=tuple(range(1, WRITE_MAX_MESSAGES_CEILING + 1)),
        count=WRITE_MAX_MESSAGES_CEILING,
        folders=("x" * MAX_FOLDER_NAME_BYTES,),
        uidvalidity=2**32 - 1,
        target="x" * MAX_FOLDER_NAME_BYTES,
    )
    record(
        "result",
        folders=("f",) * WRITE_MAX_RENAME_FOLDERS_CEILING,
        count=WRITE_MAX_RENAME_FOLDERS_CEILING,
        steps=("a",) * MAX_RENAME_STEPS,
    )


def test_l101_the_longest_result_line_of_a_rename_fits_one_file(
    log: AuditLog, audit_dir: Path
) -> None:
    # One character per branch of `escape_folder` and of the JSON escaping of its output.
    branches = ("a", '"', "\\", "\x01", "\x7f", "\xe9", "\u20ac", "\ud800", "\U0001f600")

    def bytes_per_name_byte(char: str) -> float:
        return len(json.dumps(escape_folder(char))[1:-1]) / len(
            char.encode("utf-8", "surrogatepass")
        )

    worst = max(branches, key=bytes_per_name_byte)
    name = worst * (MAX_FOLDER_NAME_BYTES // len(worst.encode("utf-8", "surrogatepass")))
    token = "a" * 64
    longest = record(
        "result",
        id=ID_A,
        account="a" * 32,
        operation=token,
        folders=(name,) * WRITE_MAX_RENAME_FOLDERS_CEILING,
        target=name,
        uidvalidity=2**32 - 1,
        count=WRITE_MAX_RENAME_FOLDERS_CEILING,
        method=token,
        outcome=token,
        steps=(token,) * MAX_RENAME_STEPS,
        error_code=token,
        special_use=token,
    )
    assert len(longest.to_line(0.0)) <= MAX_AUDIT_FILE_BYTES
    log.append(longest)
    (line,) = lines(files(audit_dir, "commits")[0])
    assert line["target"] == escape_folder(name)
    assert len(line["folders"]) == WRITE_MAX_RENAME_FOLDERS_CEILING  # type: ignore[arg-type]
    assert len(line["steps"]) == MAX_RENAME_STEPS  # type: ignore[arg-type]


def test_the_result_of_a_full_depth_create_folder_is_written(
    log: AuditLog, audit_dir: Path
) -> None:
    levels = tuple("/".join("a" * n) for n in range(1, MAX_CREATE_FOLDER_LEVELS + 1))
    steps = ("create", "subscribe") * MAX_CREATE_FOLDER_LEVELS
    log.append(record("result", operation="create_folder", folders=levels, steps=steps))
    (line,) = lines(files(audit_dir, "commits")[0])
    assert line["steps"] == list(steps)


def test_an_unknown_event_and_a_result_without_outcome_are_refused() -> None:
    assert reason_of(lambda: record("deleted")) == "invalid_record"
    assert reason_of(
        lambda: AuditRecord(event="result", id=ID_A, account="m", operation="move")
    ) == ("invalid_record")


def test_each_event_goes_to_the_file_of_its_kind(log: AuditLog, audit_dir: Path) -> None:
    for event in ("proposed", "expired", "approved", "declined", "started", "result"):
        log.append(record(event))
    proposals = files(audit_dir, "proposals")
    commits = files(audit_dir, "commits")
    assert len(proposals) == len(commits) == 1
    assert [x["event"] for x in lines(proposals[0])] == ["proposed", "expired"]
    assert [x["event"] for x in lines(commits[0])] == ["approved", "declined", "started", "result"]


@posix_only
def test_the_directory_and_files_are_private(log: AuditLog, audit_dir: Path) -> None:
    log.append(record("started"))
    assert stat.S_IMODE(audit_dir.stat().st_mode) == 0o700
    for path in audit_dir.iterdir():
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


@posix_only
def test_a_loose_directory_is_refused(audit_dir: Path, clock: Clock) -> None:
    audit_dir.mkdir(parents=True)
    audit_dir.chmod(0o755)
    assert reason_of(lambda: AuditLog(audit_dir, clock=clock).append(record())) == "mode"


def test_a_symlinked_directory_is_refused(clock: Clock, tmp_path: Path) -> None:
    other = tmp_path / "other"
    other.mkdir(mode=0o700)
    link = tmp_path / "link"
    link_directory(other, link)
    assert reason_of(lambda: AuditLog(link, clock=clock).append(record())) == "directory"
    assert os.listdir(other) == []


def test_a_directory_that_is_a_file_is_refused(audit_dir: Path, clock: Clock) -> None:
    audit_dir.parent.mkdir(parents=True)
    audit_dir.write_text("x")
    assert reason_of(lambda: AuditLog(audit_dir, clock=clock).append(record())) == "directory"


def test_started_is_flushed_to_disk_before_append_returns(
    log: AuditLog, audit_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    synced: list[int] = []
    real = os.fsync

    def spy(fd: int) -> None:
        synced.append(fd)
        real(fd)

    monkeypatch.setattr(audit_module.os, "fsync", spy)
    log.append(record("started"))
    log.append(record("started", id=ID_B))
    assert len(synced) == 2
    assert [x["id"] for x in lines(files(audit_dir, "commits")[0])] == [ID_A, ID_B]


def test_l101_a_file_rotates_before_it_passes_the_limit(log: AuditLog, audit_dir: Path) -> None:
    big = record("started", folders=tuple("\U0001f600" * 200 for _ in range(12)))
    size = len(big.to_line(0.0))
    per_file = MAX_AUDIT_FILE_BYTES // size
    for _ in range(per_file + 3):
        log.append(big)
    paths = files(audit_dir, "commits")
    assert len(paths) == 2
    sizes = sorted(p.stat().st_size for p in paths)
    assert max(sizes) <= MAX_AUDIT_FILE_BYTES
    assert max(sizes) == per_file * size
    assert sum(len(lines(p)) for p in paths) == per_file + 3
    assert not files(audit_dir, "proposals")


def test_a_line_larger_than_a_file_is_refused(
    log: AuditLog, audit_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(audit_module, "MAX_AUDIT_FILE_BYTES", 50)
    assert reason_of(lambda: log.append(record())) == "too_large"
    assert not audit_dir.exists()


def fill(directory: Path, kind: str, sizes: list[int], clock: Clock, pid: int = 4242) -> list[Path]:
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    made = []
    for index, size in enumerate(sizes):
        path = directory / f"{kind}.20260101T0000{index:02d}Z.{pid}.{index:08x}.jsonl"
        path.write_bytes(b"")
        os.truncate(path, size)
        os.chmod(path, 0o600)
        stamp = clock.now - 100_000 + index
        os.utime(path, (stamp, stamp))
        made.append(path)
    return made


def test_l102_the_oldest_files_of_the_kind_go_past_the_cap(
    log: AuditLog, audit_dir: Path, clock: Clock
) -> None:
    old = fill(audit_dir, "proposals", [6 * MIB] * 3, clock)
    assert sum(p.stat().st_size for p in old) > MAX_AUDIT_KIND_BYTES
    log.append(record("proposed"))
    assert [p.exists() for p in old] == [False, True, True]
    assert len(files(audit_dir, "proposals")) == 3


def test_l102_at_the_cap_nothing_is_removed(log: AuditLog, audit_dir: Path, clock: Clock) -> None:
    first = len(record("proposed").to_line(clock.now))
    (old,) = fill(audit_dir, "proposals", [MAX_AUDIT_KIND_BYTES - first], clock)
    log.append(record("proposed"))
    assert old.exists()
    assert len(files(audit_dir, "proposals")) == 2


def test_l102_one_byte_past_the_cap_removes_the_oldest(
    log: AuditLog, audit_dir: Path, clock: Clock
) -> None:
    first = len(record("proposed").to_line(clock.now))
    (old,) = fill(audit_dir, "proposals", [MAX_AUDIT_KIND_BYTES - first + 1], clock)
    log.append(record("proposed"))
    assert not old.exists()


def test_l102_a_flood_of_proposals_never_removes_a_commit_record(
    log: AuditLog, audit_dir: Path, clock: Clock
) -> None:
    (result_file,) = fill(audit_dir, "commits", [3 * MIB], clock)
    proposals = fill(audit_dir, "proposals", [8 * MIB, 8 * MIB, 8 * MIB], clock)
    for _ in range(5):
        log.append(record("proposed"))
    assert result_file.exists()
    assert [p.exists() for p in proposals] == [False, False, True]


def test_the_cap_of_one_kind_does_not_count_the_other(
    log: AuditLog, audit_dir: Path, clock: Clock
) -> None:
    commits = fill(audit_dir, "commits", [MAX_AUDIT_KIND_BYTES - MIB], clock)
    fill(audit_dir, "proposals", [MAX_AUDIT_KIND_BYTES - MIB], clock)
    log.append(record("proposed"))
    log.append(record("started"))
    assert commits[0].exists()


def test_a_file_in_use_by_another_server_is_never_removed(audit_dir: Path, clock: Clock) -> None:
    other = AuditLog(audit_dir, clock=clock, pid=111)
    other.append(record("proposed", id=ID_B))
    (theirs,) = files(audit_dir, "proposals")
    stamp = clock.now - 1_000_000
    os.utime(theirs, (stamp, stamp))
    old = fill(audit_dir, "proposals", [6 * MIB] * 3, clock, pid=999)
    mine = AuditLog(audit_dir, clock=clock, pid=222)
    mine.append(record("proposed"))
    assert theirs.exists()
    assert [p.exists() for p in old] == [False, True, True]
    other.append(record("proposed", id=ID_B))
    assert len(lines(theirs)) == 2


def test_when_every_old_file_is_in_use_the_cleanup_ends_and_removes_nothing(
    audit_dir: Path, clock: Clock
) -> None:
    holders = []
    for pid in (1, 2, 3):
        holder = AuditLog(audit_dir, clock=clock, pid=pid)
        holder.append(record("proposed"))
        holders.append(holder)
    paths = files(audit_dir, "proposals")
    for index, path in enumerate(paths):
        os.truncate(path, 8 * MIB)
        os.utime(path, (clock.now - 1000 + index, clock.now - 1000 + index))
    newest = AuditLog(audit_dir, clock=clock, pid=4)
    newest.append(record("proposed"))
    assert all(path.exists() for path in paths)


def peer_removes_first(
    monkeypatch: pytest.MonkeyPatch, method: str, victim: Path, error: type[OSError] | None
) -> list[str]:
    """A peer removes `victim` right before this process's first `method` call on it."""
    real = getattr(PrivateDir, method)
    fired: list[str] = []

    def racing(self: PrivateDir, name: str, *args: int) -> object:
        if name == victim.name and not fired:
            fired.append(name)
            victim.unlink()
            if error is not None:
                raise error
        return real(self, name, *args)

    monkeypatch.setattr(PrivateDir, method, racing)
    return fired


@pytest.mark.parametrize(
    ("posix", "method", "error"),
    [
        pytest.param(True, "open_file", None, marks=posix_only, id="posix-open"),
        pytest.param(True, "unlink", None, marks=posix_only, id="posix-unlink"),
        pytest.param(False, "unlink", None, id="other-not-found"),
        pytest.param(False, "unlink", PermissionError, id="other-denied"),
    ],
)
def test_l102_a_file_a_peer_removed_first_counts_as_removed(
    log: AuditLog,
    audit_dir: Path,
    clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
    posix: bool,
    method: str,
    error: type[OSError] | None,
) -> None:
    old = fill(audit_dir, "proposals", [6 * MIB] * 3, clock)
    monkeypatch.setattr(audit_module, "POSIX", posix)
    fired = peer_removes_first(monkeypatch, method, old[0], error)
    log.append(record("proposed"))
    assert fired
    assert [p.exists() for p in old] == [False, True, True]


@posix_only
def test_l102_a_peer_removing_the_same_file_does_not_protect_it(
    log: AuditLog, audit_dir: Path, clock: Clock
) -> None:
    import fcntl

    old = fill(audit_dir, "proposals", [6 * MIB] * 3, clock)
    peer = os.open(old[0], os.O_RDONLY)
    try:
        fcntl.flock(peer, fcntl.LOCK_SH | fcntl.LOCK_NB)
        log.append(record("proposed"))
    finally:
        os.close(peer)
    assert [p.exists() for p in old] == [False, True, True]


def test_l102_a_file_that_cannot_be_removed_is_kept_and_still_counted(
    log: AuditLog, audit_dir: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = fill(audit_dir, "proposals", [6 * MIB] * 3, clock)
    real = PrivateDir.unlink
    refused: list[str] = []

    def refusing(self: PrivateDir, name: str) -> None:
        if name == old[0].name:
            refused.append(name)
            raise PermissionError
        real(self, name)

    monkeypatch.setattr(audit_module, "POSIX", False)
    monkeypatch.setattr(PrivateDir, "unlink", refusing)
    log.append(record("proposed"))
    assert refused
    assert [p.exists() for p in old] == [True, False, True]


def test_a_file_of_a_server_that_ended_is_removable(audit_dir: Path, clock: Clock) -> None:
    ended = AuditLog(audit_dir, clock=clock, pid=5)
    ended.append(record("proposed"))
    (path,) = files(audit_dir, "proposals")
    ended.close()
    os.truncate(path, MAX_AUDIT_KIND_BYTES + MIB)
    os.utime(path, (clock.now - 5000, clock.now - 5000))
    AuditLog(audit_dir, clock=clock, pid=6).append(record("proposed"))
    assert not path.exists()


def test_foreign_files_are_never_removed(log: AuditLog, audit_dir: Path, clock: Clock) -> None:
    audit_dir.mkdir(parents=True, mode=0o700)
    keep = []
    for name in ("notes.txt", "proposals.jsonl", "proposals.x.jsonl.bak", "commits"):
        path = audit_dir / name
        path.write_bytes(b"")
        os.truncate(path, 20 * MIB)
        keep.append(path)
    fill(audit_dir, "proposals", [MAX_AUDIT_KIND_BYTES + MIB], clock)
    log.append(record("proposed"))
    assert all(path.exists() for path in keep)


def test_each_process_has_its_own_file_per_kind(audit_dir: Path, clock: Clock) -> None:
    a = AuditLog(audit_dir, clock=clock, pid=10)
    b = AuditLog(audit_dir, clock=clock, pid=11)
    for instance in (a, b):
        instance.append(record("proposed"))
        instance.append(record("started"))
    assert len(files(audit_dir, "proposals")) == 2
    assert len(files(audit_dir, "commits")) == 2
    assert all(len(lines(p)) == 1 for p in audit_dir.iterdir())


def test_a_second_python_process_writes_its_own_file(audit_dir: Path, log: AuditLog) -> None:
    log.append(record("started"))
    code = (
        "import sys\n"
        "from pathlib import Path\n"
        "from mailferret.approval import AuditLog, AuditRecord\n"
        "AuditLog(Path(sys.argv[1])).append(AuditRecord(event='started', id=sys.argv[2],"
        " account='main', operation='move'))\n"
    )
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-I", "-c", code, str(audit_dir), ID_B],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    paths = files(audit_dir, "commits")
    assert len(paths) == 2
    assert sorted(lines(p)[0]["id"] for p in paths) == [ID_A, ID_B]


def test_threads_appending_to_one_log_never_interleave(log: AuditLog, audit_dir: Path) -> None:
    failures: list[Exception] = []

    def work(index: int) -> None:
        try:
            for step in range(15):
                log.append(record("result", id=f"{index:016x}", steps=(f"s{step}",)))
        except Exception as error:
            failures.append(error)

    threads = [threading.Thread(target=work, args=(i,)) for i in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not failures
    (path,) = files(audit_dir, "commits")
    assert len(lines(path)) == 8 * 15


def test_a_failed_flush_is_an_error_and_the_next_line_starts_a_new_file(
    log: AuditLog, audit_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log.append(record("started"))
    ran: list[int] = []
    real = os.fsync

    def failing(fd: int) -> None:
        ran.append(fd)
        raise OSError("disk full")

    monkeypatch.setattr(audit_module.os, "fsync", failing)
    assert reason_of(lambda: log.append(record("started", id=ID_B))) == "io"
    assert ran
    monkeypatch.setattr(audit_module.os, "fsync", real)
    log.append(record("result", id=ID_B))
    paths = files(audit_dir, "commits")
    assert len(paths) == 2
    assert not [p for p in audit_dir.iterdir() if p.name.endswith(".tmp")]


def test_a_failed_first_write_leaves_nothing_behind(
    log: AuditLog, audit_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran: list[bytes] = []

    def failing(fd: int, data: bytes) -> None:
        ran.append(data)
        raise ApprovalError("io")

    monkeypatch.setattr(audit_module, "write_all", failing)
    assert reason_of(lambda: log.append(record("started"))) == "io"
    assert ran
    assert os.listdir(audit_dir) == []


def test_a_short_write_is_an_error(
    log: AuditLog, audit_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log.append(record("started"))
    ran: list[int] = []

    def failing(fd: int, data: bytes) -> None:
        ran.append(len(data))
        raise ApprovalError("io")

    monkeypatch.setattr(audit_module, "write_all", failing)
    assert reason_of(lambda: log.append(record("result", outcome="done"))) == "io"
    assert ran


def test_close_releases_the_files_and_a_later_append_starts_a_new_one(
    log: AuditLog, audit_dir: Path
) -> None:
    log.append(record("started"))
    log.close()
    log.append(record("result"))
    assert len(files(audit_dir, "commits")) == 2


def test_the_names_of_the_files_follow_the_pattern(log: AuditLog, audit_dir: Path) -> None:
    log.append(record("proposed"))
    log.append(record("started"))
    pattern = re.compile(r"(proposals|commits)\.\d{8}T\d{6}Z\.\d+\.[0-9a-f]{8}\.jsonl")
    assert all(pattern.fullmatch(p.name) for p in audit_dir.iterdir())


def test_a_clock_stepping_backwards_still_gives_unique_files(
    log: AuditLog, audit_dir: Path, clock: Clock
) -> None:
    big = record("started", folders=tuple("\U0001f600" * 200 for _ in range(12)))
    per_file = MAX_AUDIT_FILE_BYTES // len(big.to_line(0.0))
    for _ in range(per_file + 1):
        log.append(big)
        clock.now -= 2.5
    assert len(files(audit_dir, "commits")) == 2
    assert str(lines(files(audit_dir, "commits")[0])[0]["time"]).endswith("Z")
