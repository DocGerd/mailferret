"""Windows access list of the approvals and audit directories (A§2.5.4, T-31).

The checks compare SIDs from `icacls /save` (SDDL), not localised account names. The parser
tests run everywhere; the filesystem tests run on Windows.
"""

from __future__ import annotations

import csv
import io
import re
import subprocess
from pathlib import Path

import pytest

from mailferret.approval import ApprovalStore, AuditLog
from mailferret.approval.records import DECISION_SUFFIX, PROPOSAL_SUFFIX
from tests.unit.approval.helpers import (
    ID_A,
    make_decision,
    make_proposal,
    private_dir,
    windows_only,
)
from tests.unit.approval.test_audit import record

ALIASES = {
    "S-1-5-32-544": "BA",
    "S-1-5-18": "SY",
    "S-1-3-0": "CO",
    "S-1-3-4": "OW",
}
_ACE = re.compile(r"\(([^()]*)\)")


def trustees_of(sddl: str) -> set[str]:
    """Trustees of the DACL entries in an SDDL string, well-known SIDs as their aliases."""
    start = sddl.find("D:")
    assert start >= 0, f"no DACL in {sddl!r}"
    end = sddl.find("S:", start)
    dacl = sddl[start : end if end >= 0 else len(sddl)]
    found: set[str] = set()
    for ace in _ACE.findall(dacl):
        fields = ace.split(";")
        assert len(fields) >= 6, f"unreadable entry {ace!r} in {sddl!r}"
        found.add(ALIASES.get(fields[5], fields[5]))
    return found


def foreign_trustees(sddl: str, own_sid: str) -> set[str]:
    return trustees_of(sddl) - {"BA", "SY", "CO", "OW", own_sid}


def test_the_parser_reads_the_trustee_of_every_entry() -> None:
    sddl = "D:PAI(A;OICI;FA;;;S-1-5-32-544)(A;OICI;FA;;;SY)(A;OICI;FA;;;S-1-5-21-1-2-3-1001)"
    assert trustees_of(sddl) == {"BA", "SY", "S-1-5-21-1-2-3-1001"}
    assert foreign_trustees(sddl, "S-1-5-21-1-2-3-1001") == set()


@pytest.mark.parametrize("trustee", ["WD", "BU", "AU", "IU", "S-1-1-0", "S-1-5-32-545"])
def test_a_foreign_trustee_is_found(trustee: str) -> None:
    sddl = f"D:PAI(A;OICI;FA;;;BA)(A;OICI;FRFX;;;{trustee})"
    assert foreign_trustees(sddl, "S-1-5-21-1-2-3-1001") == {trustee}


def test_the_sacl_is_not_read_as_the_dacl() -> None:
    sddl = "D:PAI(A;OICI;FA;;;BA)S:(AU;SA;FA;;;WD)"
    assert trustees_of(sddl) == {"BA"}


def sddl_of(path: Path, scratch: Path) -> str:
    out = scratch / f"acl-{abs(hash(path))}.txt"
    subprocess.run(  # noqa: S603
        ["icacls", str(path), "/save", str(out)],  # noqa: S607
        check=True,
        capture_output=True,
        timeout=60,
        stdin=subprocess.DEVNULL,
    )
    raw = out.read_bytes()
    text = raw.decode("utf-16") if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else raw.decode("utf-8")
    return "".join(line for line in text.splitlines() if line.startswith("D:"))


def own_sid() -> str:
    done = subprocess.run(
        ["whoami", "/user", "/fo", "csv", "/nh"],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
        stdin=subprocess.DEVNULL,
    )
    row = next(csv.reader(io.StringIO(done.stdout)))
    return row[1]


@windows_only
def test_the_created_directories_and_files_have_no_entry_for_other_users(tmp_path: Path) -> None:
    store = ApprovalStore(private_dir(tmp_path))
    digest = store.write_proposal(make_proposal())
    store.write_decision(make_decision(sha=digest))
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
        assert len(targets) == 5
        for target in targets:
            sddl = sddl_of(target, scratch)
            assert trustees_of(sddl), f"empty access list on {target.name}: {sddl!r}"
            assert not foreign_trustees(sddl, sid), f"{target.name}: {sddl!r}"
    finally:
        audit.close()


@windows_only
def test_a_directory_that_already_existed_is_not_checked_on_windows(tmp_path: Path) -> None:
    directory = private_dir(tmp_path)
    directory.mkdir(parents=True)
    store = ApprovalStore(directory)
    digest = store.write_proposal(make_proposal())
    store.write_decision(make_decision(sha=digest))
    assert store.read_proposal(ID_A) is not None
    assert store.read_decision(ID_A) is not None
