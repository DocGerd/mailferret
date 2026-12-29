from __future__ import annotations

import os
import shutil
import stat
import threading
from pathlib import Path

import pytest

from mailferret.approval import ApprovalError, ApprovalStore, decision_binds
from mailferret.approval import _fs as fs_module
from mailferret.approval import store as store_module
from mailferret.approval.records import (
    DECISION_SUFFIX,
    PROPOSAL_SUFFIX,
    encode_decision,
    encode_proposal,
    sha256_hex,
)
from mailferret.limits import MAX_PROPOSAL_FILE_BYTES, PROPOSAL_LIFETIME_SECONDS
from tests.unit.approval.helpers import (
    ID_A,
    ID_B,
    Clock,
    link_directory,
    link_file,
    make_decision,
    make_proposal,
    posix_only,
    private_dir,
)

MARGIN = store_module.SWEEP_MARGIN_SECONDS


def reason_of(call: object) -> str:
    assert callable(call)
    with pytest.raises(ApprovalError) as info:
        call()
    return info.value.reason


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def store(tmp_path: Path, clock: Clock) -> ApprovalStore:
    return ApprovalStore(private_dir(tmp_path), clock=clock)


def put(store: ApprovalStore, name: str, data: bytes, *, mode: int = 0o600) -> Path:
    store.ensure_directory()
    path = store.directory / name
    path.write_bytes(data)
    path.chmod(mode)
    return path


def test_a_proposal_is_written_read_and_hashed(store: ApprovalStore) -> None:
    digest = store.write_proposal(make_proposal())
    stored = store.read_proposal(ID_A)
    assert stored is not None
    assert stored.proposal == make_proposal()
    assert stored.sha256 == digest == sha256_hex(stored.raw)
    assert (store.directory / (ID_A + PROPOSAL_SUFFIX)).read_bytes() == stored.raw


def test_a_decision_is_written_read_and_bound(store: ApprovalStore) -> None:
    digest = store.write_proposal(make_proposal())
    store.write_decision(make_decision(sha=digest))
    stored = store.read_decision(ID_A)
    assert stored is not None
    assert decision_binds(stored.decision, digest)
    assert sorted(os.listdir(store.directory)) == [ID_A + DECISION_SUFFIX, ID_A + PROPOSAL_SUFFIX]


def test_nothing_is_found_for_an_id_without_files(store: ApprovalStore) -> None:
    assert store.read_proposal(ID_A) is None
    assert store.read_decision(ID_A) is None
    store.ensure_directory()
    assert store.read_proposal(ID_A) is None
    assert store.read_decision(ID_A) is None


def test_the_cli_side_does_not_create_the_directory(store: ApprovalStore) -> None:
    assert reason_of(lambda: store.write_decision(make_decision())) == "directory"
    assert not store.directory.exists()
    assert store.read_proposal(ID_A) is None
    assert not store.directory.exists()
    store.delete(ID_A)
    assert store.sweep() == 0
    assert not store.directory.exists()


def test_a_proposal_is_never_overwritten(store: ApprovalStore) -> None:
    store.write_proposal(make_proposal())
    other = make_proposal(preview={"summary": "other"})
    assert reason_of(lambda: store.write_proposal(other)) == "exists"
    stored = store.read_proposal(ID_A)
    assert stored is not None
    assert stored.proposal == make_proposal()


def test_running_approve_again_replaces_the_decision(store: ApprovalStore) -> None:
    digest = store.write_proposal(make_proposal())
    store.write_decision(make_decision(sha=digest, decision="approved"))
    store.write_decision(make_decision(sha=digest, decision="declined"))
    stored = store.read_decision(ID_A)
    assert stored is not None
    assert stored.decision.decision == "declined"
    assert sorted(os.listdir(store.directory)) == [ID_A + DECISION_SUFFIX, ID_A + PROPOSAL_SUFFIX]


def test_a_decision_copied_from_another_proposal_is_refused(store: ApprovalStore) -> None:
    store.write_proposal(make_proposal(ID_A))
    store.write_proposal(make_proposal(ID_B))
    store.write_decision(make_decision(ID_A))
    shutil.copy(
        store.directory / (ID_A + DECISION_SUFFIX), store.directory / (ID_B + DECISION_SUFFIX)
    )
    assert reason_of(lambda: store.read_decision(ID_B)) == "id_mismatch"


def test_a_proposal_file_renamed_to_another_id_is_refused(store: ApprovalStore) -> None:
    store.write_proposal(make_proposal(ID_A))
    os.rename(
        store.directory / (ID_A + PROPOSAL_SUFFIX), store.directory / (ID_B + PROPOSAL_SUFFIX)
    )
    assert reason_of(lambda: store.read_proposal(ID_B)) == "id_mismatch"


def test_an_edited_or_swapped_proposal_no_longer_matches_the_decision(store: ApprovalStore) -> None:
    digest = store.write_proposal(make_proposal())
    store.write_decision(make_decision(sha=digest))
    put(store, ID_A + PROPOSAL_SUFFIX, encode_proposal(make_proposal(preview={"summary": "evil"})))
    stored = store.read_proposal(ID_A)
    decision = store.read_decision(ID_A)
    assert stored is not None
    assert decision is not None
    assert stored.sha256 != digest
    assert not decision_binds(decision.decision, stored.sha256)


@pytest.mark.parametrize(
    "bad",
    ["", "..", "../x", "a" * 15, "A" * 16, ID_A + "\n", ID_A + "/", "\u0660" * 16, "x/" + "a" * 14],
)
def test_a_bad_id_is_refused_before_any_file_access(
    store: ApprovalStore, monkeypatch: pytest.MonkeyPatch, bad: str
) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("the file system was touched")

    monkeypatch.setattr(store_module, "open_private_dir", forbidden)
    for call in (
        lambda: store.read_proposal(bad),
        lambda: store.read_decision(bad),
        lambda: store.delete(bad),
    ):
        assert reason_of(call) == "invalid_id"


@posix_only
def test_the_directory_and_files_are_private(store: ApprovalStore) -> None:
    store.write_proposal(make_proposal())
    store.write_decision(make_decision())
    assert stat.S_IMODE(store.directory.stat().st_mode) == 0o700
    for name in os.listdir(store.directory):
        assert stat.S_IMODE((store.directory / name).stat().st_mode) == 0o600


@posix_only
@pytest.mark.parametrize("mode", [0o750, 0o770, 0o705, 0o755, 0o707])
def test_a_directory_open_to_group_or_other_is_refused(store: ApprovalStore, mode: int) -> None:
    store.write_proposal(make_proposal())
    store.directory.chmod(mode)
    for call in (
        lambda: store.read_proposal(ID_A),
        lambda: store.write_proposal(make_proposal(ID_B)),
        lambda: store.write_decision(make_decision()),
        lambda: store.delete(ID_A),
        lambda: store.sweep(),
        lambda: store.ensure_directory(),
    ):
        assert reason_of(call) == "mode"
    assert stat.S_IMODE(store.directory.stat().st_mode) == mode


@posix_only
def test_a_directory_of_another_owner_is_refused(
    store: ApprovalStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.ensure_directory()
    real_uid = os.geteuid()
    monkeypatch.setattr(fs_module.os, "geteuid", lambda: real_uid + 1)
    assert reason_of(lambda: store.read_proposal(ID_A)) == "owner"


@posix_only
def test_a_file_of_another_owner_is_refused(
    store: ApprovalStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.write_proposal(make_proposal())
    real = fs_module._check_owner_and_mode
    seen: list[str] = []

    def second_check_is_foreign(st: os.stat_result) -> None:
        seen.append("call")
        if stat.S_ISREG(st.st_mode):
            monkeypatch.setattr(fs_module.os, "geteuid", lambda: st.st_uid + 1)
        real(st)

    monkeypatch.setattr(fs_module, "_check_owner_and_mode", second_check_is_foreign)
    assert reason_of(lambda: store.read_proposal(ID_A)) == "owner"
    assert len(seen) == 2


@posix_only
@pytest.mark.parametrize("mode", [0o640, 0o604, 0o644, 0o660, 0o666, 0o602])
def test_a_file_open_to_group_or_other_is_refused(store: ApprovalStore, mode: int) -> None:
    store.write_proposal(make_proposal())
    store.write_decision(make_decision())
    (store.directory / (ID_A + PROPOSAL_SUFFIX)).chmod(mode)
    (store.directory / (ID_A + DECISION_SUFFIX)).chmod(mode)
    assert reason_of(lambda: store.read_proposal(ID_A)) == "mode"
    assert reason_of(lambda: store.read_decision(ID_A)) == "mode"


def test_a_symlinked_file_is_refused_and_never_followed(
    store: ApprovalStore, tmp_path: Path
) -> None:
    store.ensure_directory()
    target = tmp_path / "forged.json"
    target.write_bytes(encode_proposal(make_proposal()))
    target.chmod(0o600)
    link_file(target, store.directory / (ID_A + PROPOSAL_SUFFIX))
    link_file(tmp_path / "missing.json", store.directory / (ID_A + DECISION_SUFFIX))
    assert reason_of(lambda: store.read_proposal(ID_A)) == "not_regular"
    assert reason_of(lambda: store.read_decision(ID_A)) == "not_regular"


@posix_only
def test_a_symlinked_file_is_replaced_not_followed_by_a_write(
    store: ApprovalStore, tmp_path: Path
) -> None:
    store.ensure_directory()
    victim = tmp_path / "victim.txt"
    victim.write_text("keep")
    os.symlink(victim, store.directory / (ID_A + DECISION_SUFFIX))
    store.write_decision(make_decision())
    assert victim.read_text() == "keep"
    assert not (store.directory / (ID_A + DECISION_SUFFIX)).is_symlink()
    assert store.read_decision(ID_A) is not None


def test_a_symlinked_directory_is_refused(store: ApprovalStore, tmp_path: Path) -> None:
    real = tmp_path / "elsewhere"
    real.mkdir(mode=0o700)
    (real / (ID_A + PROPOSAL_SUFFIX)).write_bytes(encode_proposal(make_proposal()))
    store.directory.parent.mkdir(parents=True)
    link_directory(real, store.directory)
    for call in (
        lambda: store.read_proposal(ID_A),
        lambda: store.write_proposal(make_proposal(ID_B)),
        lambda: store.write_decision(make_decision()),
        lambda: store.delete(ID_A),
        lambda: store.sweep(),
    ):
        assert reason_of(call) == "directory"
    assert sorted(os.listdir(real)) == [ID_A + PROPOSAL_SUFFIX]


def test_a_directory_that_is_a_file_is_refused(store: ApprovalStore) -> None:
    store.directory.parent.mkdir(parents=True)
    store.directory.write_text("x")
    assert reason_of(lambda: store.read_proposal(ID_A)) == "directory"
    assert reason_of(lambda: store.write_proposal(make_proposal())) == "directory"


@posix_only
def test_the_directory_swapped_for_a_symlink_during_a_read_is_detected(
    store: ApprovalStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.write_proposal(make_proposal())
    attacker = tmp_path / "attacker"
    attacker.mkdir(mode=0o700)
    (attacker / (ID_A + PROPOSAL_SUFFIX)).write_bytes(
        encode_proposal(make_proposal(preview={"summary": "forged"}))
    )
    (attacker / (ID_A + PROPOSAL_SUFFIX)).chmod(0o600)
    real_read = fs_module.PrivateDir.read_file
    swapped: list[bool] = []

    def swap_then_read(self: fs_module.PrivateDir, name: str, limit: int) -> bytes | None:
        moved = tmp_path / "moved"
        os.rename(store.directory, moved)
        os.symlink(attacker, store.directory)
        swapped.append(True)
        return real_read(self, name, limit)

    monkeypatch.setattr(fs_module.PrivateDir, "read_file", swap_then_read)
    assert reason_of(lambda: store.read_proposal(ID_A)) == "changed"
    assert swapped == [True]


def test_a_read_never_asks_for_more_than_one_byte_past_its_limit(
    store: ApprovalStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.ensure_directory()
    name = ID_A + PROPOSAL_SUFFIX
    (store.directory / name).touch(mode=0o600)
    directory = fs_module.open_private_dir(store.directory, create=False)
    assert directory is not None
    limit = 100
    handed = 0
    over: list[int] = []

    def endless(fd: int, size: int) -> bytes:
        """A file that outgrew its ``fstat`` size, read in pieces."""
        nonlocal handed
        if size > limit + 1 - handed:
            over.append(size)
        piece = min(size, 40)
        handed += piece
        return b"x" * piece

    with directory, monkeypatch.context() as patched:
        patched.setattr(fs_module.os, "read", endless)
        assert reason_of(lambda: directory.read_file(name, limit)) == "too_large"
    assert over == []
    assert handed == limit + 1


@posix_only
def test_a_fifo_is_refused_without_blocking(store: ApprovalStore) -> None:
    store.ensure_directory()
    os.mkfifo(store.directory / (ID_A + PROPOSAL_SUFFIX), 0o600)
    os.mkfifo(store.directory / (ID_A + DECISION_SUFFIX), 0o600)
    outcome: list[str] = []

    def attempt() -> None:
        outcome.append(reason_of(lambda: store.read_proposal(ID_A)))
        outcome.append(reason_of(lambda: store.read_decision(ID_A)))

    worker = threading.Thread(target=attempt, daemon=True)
    worker.start()
    worker.join(10)
    assert not worker.is_alive()
    assert outcome == ["not_regular", "not_regular"]


@posix_only
def test_a_directory_in_place_of_a_file_is_refused(store: ApprovalStore) -> None:
    store.ensure_directory()
    (store.directory / (ID_A + PROPOSAL_SUFFIX)).mkdir(mode=0o700)
    assert reason_of(lambda: store.read_proposal(ID_A)) == "not_regular"


def test_l98_a_file_over_the_limit_is_refused_and_one_at_it_is_only_malformed(
    store: ApprovalStore,
) -> None:
    put(store, ID_A + PROPOSAL_SUFFIX, b"x" * MAX_PROPOSAL_FILE_BYTES)
    assert reason_of(lambda: store.read_proposal(ID_A)) == "malformed"
    put(store, ID_A + PROPOSAL_SUFFIX, b"x" * (MAX_PROPOSAL_FILE_BYTES + 1))
    assert reason_of(lambda: store.read_proposal(ID_A)) == "too_large"
    put(store, ID_A + DECISION_SUFFIX, b"x" * (MAX_PROPOSAL_FILE_BYTES + 1))
    assert reason_of(lambda: store.read_decision(ID_A)) == "too_large"


def test_a_file_that_grows_while_it_is_read_is_refused(
    store: ApprovalStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.write_proposal(make_proposal())
    real_fstat = os.fstat
    calls: list[int] = []

    class Small:
        def __init__(self, st: os.stat_result) -> None:
            self.st_mode = st.st_mode
            self.st_uid = st.st_uid
            self.st_size = 10

    def lying_fstat(fd: int) -> object:
        st = real_fstat(fd)
        if stat.S_ISREG(st.st_mode):
            calls.append(fd)
            return Small(st)
        return st

    path = store.directory / (ID_A + PROPOSAL_SUFFIX)
    with path.open("ab") as handle:
        handle.write(b" " * MAX_PROPOSAL_FILE_BYTES)
    monkeypatch.setattr(fs_module.os, "fstat", lying_fstat)
    assert reason_of(lambda: store.read_proposal(ID_A)) == "too_large"
    assert calls


def test_every_truncation_of_a_proposal_is_refused(store: ApprovalStore) -> None:
    data = encode_proposal(make_proposal())
    for length in range(len(data)):
        put(store, ID_A + PROPOSAL_SUFFIX, data[:length])
        assert reason_of(lambda: store.read_proposal(ID_A)) == "malformed", length
    put(store, ID_A + PROPOSAL_SUFFIX, data)
    assert store.read_proposal(ID_A) is not None


def test_every_truncation_of_a_decision_is_refused(store: ApprovalStore) -> None:
    data = encode_decision(make_decision())
    for length in range(len(data)):
        put(store, ID_A + DECISION_SUFFIX, data[:length])
        assert reason_of(lambda: store.read_decision(ID_A)) == "malformed", length


@pytest.mark.parametrize(
    ("old", "new", "expected"),
    [
        (b'"format":1', b'"format":2', "format"),
        (
            b'"targets":{"folder":"INBOX","uids":[1,2]}}',
            b'"targets":{"folder":"INBOX","uids":[1,2]},"zz":1}',
            "fields",
        ),
        (b'"operation":"move",', b"", "fields"),
    ],
)
def test_an_unknown_format_or_unknown_or_missing_field_is_refused(
    store: ApprovalStore, old: bytes, new: bytes, expected: str
) -> None:
    data = encode_proposal(make_proposal()).replace(old, new)
    assert data != encode_proposal(make_proposal())
    put(store, ID_A + PROPOSAL_SUFFIX, data)
    assert reason_of(lambda: store.read_proposal(ID_A)) == expected


def test_delete_removes_both_files_and_a_missing_one_is_fine(store: ApprovalStore) -> None:
    store.write_proposal(make_proposal())
    store.write_decision(make_decision())
    store.write_proposal(make_proposal(ID_B))
    store.delete(ID_A)
    store.delete(ID_A)
    assert os.listdir(store.directory) == [ID_B + PROPOSAL_SUFFIX]


def age(store: ApprovalStore, name: str, seconds_old: float, clock: Clock) -> Path:
    path = store.directory / name
    stamp = clock.now - seconds_old
    os.utime(path, (stamp, stamp))
    return path


def test_the_sweep_spares_young_files_and_removes_old_ones(
    store: ApprovalStore, clock: Clock
) -> None:
    limit = PROPOSAL_LIFETIME_SECONDS + MARGIN
    names = [
        ID_A + PROPOSAL_SUFFIX,
        ID_A + DECISION_SUFFIX,
        ID_B + PROPOSAL_SUFFIX,
        ID_B + DECISION_SUFFIX,
        ID_B + PROPOSAL_SUFFIX + ".0123456789abcdef.tmp",
        ID_A + PROPOSAL_SUFFIX + ".fedcba9876543210.tmp",
    ]
    store.ensure_directory()
    for name in names:
        put(store, name, b"{}")
    ages = [limit + 1, limit + 1, limit, limit - 1, 1, limit + 1000]
    for name, seconds in zip(names, ages, strict=True):
        age(store, name, seconds, clock)
    assert store.sweep() == 3
    assert sorted(os.listdir(store.directory)) == sorted([names[2], names[3], names[4]])


def test_the_sweep_spares_a_file_dated_in_the_future(store: ApprovalStore, clock: Clock) -> None:
    store.write_proposal(make_proposal())
    path = age(store, ID_A + PROPOSAL_SUFFIX, -10_000, clock)
    assert store.sweep() == 0
    assert path.exists()
    clock.now -= 5.0
    assert store.sweep() == 0
    assert path.exists()


def test_the_sweep_touches_only_names_of_the_pattern(store: ApprovalStore, clock: Clock) -> None:
    store.ensure_directory()
    others = [
        "notes.txt",
        ID_A + ".proposal.json.bak",
        "ABCDEF0123456789.proposal.json",
        ID_A + ".proposal.json.tmp",
        ID_A + ".audit.json",
        ".hidden",
    ]
    for name in others:
        put(store, name, b"x")
        age(store, name, 10 * PROPOSAL_LIFETIME_SECONDS, clock)
    (store.directory / (ID_B + PROPOSAL_SUFFIX)).mkdir()
    age(store, ID_B + PROPOSAL_SUFFIX, 10 * PROPOSAL_LIFETIME_SECONDS, clock)
    assert store.sweep() == 0
    assert sorted(os.listdir(store.directory)) == sorted([*others, ID_B + PROPOSAL_SUFFIX])


@posix_only
def test_the_sweep_removes_an_old_symlink_but_not_its_target(
    store: ApprovalStore, clock: Clock, tmp_path: Path
) -> None:
    store.ensure_directory()
    target = tmp_path / "target.txt"
    target.write_text("keep")
    link = store.directory / (ID_A + PROPOSAL_SUFFIX)
    os.symlink(target, link)
    os.utime(link, (clock.now - 10_000, clock.now - 10_000), follow_symlinks=False)
    assert store.sweep() == 1
    assert target.read_text() == "keep"
    assert not os.path.lexists(link)


def test_temporary_names_are_unique_and_leave_nothing_behind_under_threads(
    store: ApprovalStore,
) -> None:
    store.ensure_directory()
    ids = [f"{n:016x}" for n in range(1, 25)]
    failures: list[Exception] = []

    def work(proposal_id: str) -> None:
        try:
            digest = store.write_proposal(make_proposal(proposal_id))
            for _ in range(5):
                store.write_decision(make_decision(proposal_id, sha=digest))
        except Exception as error:
            failures.append(error)

    threads = [threading.Thread(target=work, args=(i,)) for i in ids]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not failures
    names = os.listdir(store.directory)
    assert len(names) == 2 * len(ids)
    assert not [n for n in names if n.endswith(".tmp")]


@posix_only
def test_racing_writers_of_one_decision_leave_a_whole_file(store: ApprovalStore) -> None:
    digest = store.write_proposal(make_proposal())
    failures: list[Exception] = []

    def work(value: str) -> None:
        for _ in range(20):
            try:
                store.write_decision(make_decision(sha=digest, decision=value))
                assert store.read_decision(ID_A) is not None
            except Exception as error:
                failures.append(error)

    threads = [threading.Thread(target=work, args=(v,)) for v in ("approved", "declined") * 3]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not failures
    assert not [n for n in os.listdir(store.directory) if n.endswith(".tmp")]


@posix_only
def test_a_failed_write_leaves_no_temporary_file(
    store: ApprovalStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.ensure_directory()
    ran: list[bool] = []

    def failing(fd: int) -> None:
        ran.append(True)
        raise OSError("disk full")

    monkeypatch.setattr(fs_module.os, "fsync", failing)
    assert reason_of(lambda: store.write_proposal(make_proposal())) == "io"
    assert ran
    assert os.listdir(store.directory) == []
