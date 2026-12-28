from __future__ import annotations

import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from mailferret.approval import DecisionRecord, Proposal
from mailferret.approval.records import encode_proposal, sha256_hex

ID_A = "0123456789abcdef"
ID_B = "fedcba9876543210"
T0 = datetime(2026, 12, 18, 12, 0, 0, tzinfo=UTC)

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="POSIX owner, mode and FIFO")
windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows access list")


class Clock:
    """A settable clock in epoch seconds; tests never read or wait on real time."""

    def __init__(self, now: float = 1_800_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def link_file(target: Path, link: Path) -> None:
    try:
        os.symlink(target, link)
    except OSError:
        if sys.platform != "win32":
            raise
        pytest.skip("cannot create a symbolic link")


def link_directory(target: Path, link: Path) -> None:
    """A symlink, on Windows a junction: it needs no privilege and lstat calls it a directory."""
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        os.symlink(target, link)


def make_proposal(
    proposal_id: str = ID_A,
    *,
    preview: dict[str, object] | None = None,
    operation: str = "move",
    account: str = "main",
) -> Proposal:
    return Proposal(
        id=proposal_id,
        operation=operation,
        account=account,
        created_at=T0,
        expires_at=T0 + timedelta(seconds=300),
        targets={"folder": "INBOX", "uids": [1, 2]},
        preview=preview if preview is not None else {"summary": "Move 2 messages"},  # type: ignore[arg-type]
    )


def make_decision(
    proposal_id: str = ID_A, *, decision: str = "approved", sha: str | None = None
) -> DecisionRecord:
    return DecisionRecord(
        id=proposal_id,
        decision="approved" if decision == "approved" else "declined",
        proposal_sha256=sha if sha is not None else sha256_hex(encode_proposal(make_proposal())),
        decided_at=T0 + timedelta(seconds=5),
    )


def private_dir(tmp_path: Path, name: str = "approvals") -> Path:
    return tmp_path / "data" / name
