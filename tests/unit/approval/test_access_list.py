"""Windows access list of the approvals and audit directories (A§2.5.4, T-31).

The checks compare SIDs from `icacls /save` (SDDL), not localised account names. The parser
tests run everywhere; the filesystem tests run on Windows.
"""

from __future__ import annotations

import codecs
import csv
import io
import subprocess
from collections.abc import Sequence
from pathlib import Path

import pytest

from mailferret.approval import ApprovalStore, AuditLog
from mailferret.approval.records import DECISION_SUFFIX, PROPOSAL_SUFFIX
from tests.unit.approval.access_list import (
    ALIASES,
    decode_save,
    foreign_trustees,
    save_acl,
    sddl_in,
    trustees_of,
)
from tests.unit.approval.helpers import (
    ID_A,
    make_decision,
    make_proposal,
    private_dir,
    windows_only,
)
from tests.unit.approval.test_audit import record


def test_the_parser_reads_the_trustee_of_every_entry() -> None:
    sddl = "D:PAI(A;OICI;FA;;;S-1-5-32-544)(A;OICI;FA;;;SY)(A;OICI;FA;;;S-1-5-21-1-2-3-1001)"
    assert trustees_of(sddl) == {"BA", "SY", "S-1-5-21-1-2-3-1001"}
    assert foreign_trustees(sddl, "S-1-5-21-1-2-3-1001") == set()


@pytest.mark.parametrize("trustee", ["WD", "BU", "AU", "IU", "S-1-1-0", "S-1-5-32-545"])
def test_a_foreign_trustee_is_found(trustee: str) -> None:
    sddl = f"D:PAI(A;OICI;FA;;;BA)(A;OICI;FRFX;;;{trustee})"
    assert foreign_trustees(sddl, "S-1-5-21-1-2-3-1001") == {ALIASES.get(trustee, trustee)}


def test_the_sacl_is_not_read_as_the_dacl() -> None:
    sddl = "D:PAI(A;OICI;FA;;;BA)S:(AU;SA;FA;;;WD)"
    assert trustees_of(sddl) == {"BA"}


OWN = "S-1-5-21-1-2-3-1001"
SAVED = "approvals\r\nD:PAI(A;OICI;FA;;;BA)\r\n"


@pytest.mark.parametrize(
    "raw",
    [
        codecs.BOM_UTF16_LE + SAVED.encode("utf-16-le"),
        codecs.BOM_UTF16_BE + SAVED.encode("utf-16-be"),
        SAVED.encode("utf-16-le"),
        SAVED.encode("utf-8"),
    ],
    ids=["bom-le", "bom-be", "bare-le", "utf-8"],
)
def test_the_saved_file_is_decoded(raw: bytes) -> None:
    assert decode_save(raw) == SAVED


@pytest.mark.parametrize("name", ["approvals", "D:", "D:\\data\\approvals"])
def test_the_name_line_is_not_read_as_the_sddl(name: str) -> None:
    assert sddl_in(f"{name}\r\nD:P(A;;FA;;;SY)\r\n") == "D:P(A;;FA;;;SY)"


@pytest.mark.parametrize(
    "text",
    [
        "",
        "approvals\r\n",
        "D:P(A;;FA;;;SY)\r\n",
        "approvals\r\nS:(AU;SA;FA;;;WD)\r\n",
        "a\r\nD:P(A;;FA;;;SY)\r\nb\r\nD:P(A;;FA;;;WD)\r\n",
    ],
)
def test_any_other_shape_is_refused(text: str) -> None:
    with pytest.raises(ValueError, match="line"):
        sddl_in(text)


def test_the_local_administrator_alias_is_own_only_for_rid_500() -> None:
    sddl = "D:P(A;;FA;;;LA)"
    assert foreign_trustees(sddl, "S-1-5-21-1-2-3-500") == set()
    assert foreign_trustees(sddl, OWN) == {"LA"}


def fake_icacls(
    monkeypatch: pytest.MonkeyPatch, content: bytes | None, returncode: int
) -> list[Sequence[str]]:
    calls: list[Sequence[str]] = []

    def run(
        args: Sequence[str], *, check: bool, capture_output: bool, timeout: float, stdin: int
    ) -> subprocess.CompletedProcess[bytes]:
        calls.append(args)
        if content is not None:
            Path(args[3]).write_bytes(content)
        return subprocess.CompletedProcess(args, returncode, b"out", b"err")

    monkeypatch.setattr(subprocess, "run", run)
    return calls


@pytest.mark.parametrize(
    ("content", "returncode", "problem"),
    [
        (SAVED.encode("utf-16-le"), 0, None),
        (SAVED.encode("utf-16-le"), 5, "icacls failed"),
        (b"", 0, "ValueError"),
        (None, 0, "FileNotFoundError"),
        (b"\xff\xff\xff", 0, "UnicodeDecodeError"),
        (b"approvals\nD:PAI\n", 0, "empty access list"),
    ],
)
def test_a_save_that_gives_no_access_list_is_a_reported_problem(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    content: bytes | None,
    returncode: int,
    problem: str | None,
) -> None:
    calls = fake_icacls(monkeypatch, content, returncode)
    saved = save_acl(tmp_path / "approvals", tmp_path / "out", OWN)
    assert len(calls) == 1
    if problem is None:
        assert saved.problem is None
        assert saved.trustees == {"BA"}
    else:
        assert saved.problem is not None
        assert saved.problem.startswith(problem)
    for part in (f"exit={returncode}", "b'out'", "b'err'", "len=", "raw="):
        assert part in saved.report


@pytest.mark.parametrize(
    "error",
    [subprocess.TimeoutExpired("icacls", 60, b"out", b"err"), FileNotFoundError("icacls")],
    ids=["timeout", "missing"],
)
def test_an_icacls_that_does_not_run_is_a_reported_problem(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, error: Exception
) -> None:
    calls: list[Sequence[str]] = []

    def run(
        args: Sequence[str], *, check: bool, capture_output: bool, timeout: float, stdin: int
    ) -> subprocess.CompletedProcess[bytes]:
        calls.append(args)
        raise error

    monkeypatch.setattr(subprocess, "run", run)
    saved = save_acl(tmp_path / "approvals", tmp_path / "out", OWN)
    assert len(calls) == 1
    assert saved.problem is not None
    assert type(error).__name__ in saved.problem
    for part in ("exit=None", "stdout=", "stderr=", "raw="):
        assert part in saved.report


def own_sid() -> str:
    done = subprocess.run(
        ["whoami", "/user", "/fo", "csv", "/nh"],  # noqa: S607
        check=False,
        capture_output=True,
        timeout=60,
        stdin=subprocess.DEVNULL,
    )
    report = f"exit={done.returncode} stdout={done.stdout!r} stderr={done.stderr!r}"
    assert done.returncode == 0, report
    row = next(csv.reader(io.StringIO(done.stdout.decode("ascii", "replace"))), [])
    assert len(row) == 2, report
    assert row[1].startswith("S-1-"), report
    return row[1]


@windows_only
def test_the_created_directories_and_files_have_no_entry_for_other_users(tmp_path: Path) -> None:
    # pytest's tmp_path may be restrictive itself: without an inheritable foreign entry on the
    # parent, a directory created without its own access list would pass.
    grant = subprocess.run(  # noqa: S603
        ["icacls", str(tmp_path), "/grant", "*S-1-5-32-545:(OI)(CI)R"],  # noqa: S607
        check=False,
        capture_output=True,
        timeout=60,
        stdin=subprocess.DEVNULL,
    )
    granted = f"grant: exit={grant.returncode} stdout={grant.stdout!r} stderr={grant.stderr!r}"
    assert grant.returncode == 0, granted
    store = ApprovalStore(private_dir(tmp_path))
    digest = store.write_proposal(make_proposal())
    store.write_decision(make_decision(sha=digest))
    control = private_dir(tmp_path, "control")
    control.mkdir()
    audit = AuditLog(private_dir(tmp_path, "audit"))
    try:
        audit.append(record("started"))
        scratch = tmp_path / "scratch"
        scratch.mkdir()
        sid = own_sid()
        targets = [
            store.directory,
            store.directory / (ID_A + PROPOSAL_SUFFIX),
            store.directory / (ID_A + DECISION_SUFFIX),
            audit.directory,
            *sorted(audit.directory.iterdir()),
        ]
        saved = [save_acl(path, scratch / f"{i}.txt", sid) for i, path in enumerate(targets)]
        parent = save_acl(tmp_path, scratch / "parent.txt", sid)
        inherited = save_acl(control, scratch / "control.txt", sid)
    finally:
        audit.close()
    message = "\n".join(
        [f"own SID {sid}", granted]
        + [one.report for one in saved]
        + [f"parent {parent.report}", f"control {inherited.report}"]
    )
    assert inherited.problem is None, message
    assert "BU" in inherited.foreign, message
    assert len(saved) == 5, message
    assert all(one.problem is None and not one.foreign for one in saved), message


@windows_only
def test_a_directory_that_already_existed_is_not_checked_on_windows(tmp_path: Path) -> None:
    directory = private_dir(tmp_path)
    directory.mkdir(parents=True)
    store = ApprovalStore(directory)
    digest = store.write_proposal(make_proposal())
    store.write_decision(make_decision(sha=digest))
    assert store.read_proposal(ID_A) is not None
    assert store.read_decision(ID_A) is not None
