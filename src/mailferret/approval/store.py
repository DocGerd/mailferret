"""The directory and file channel between the server and `mailferret approve` (A§2.5.4)."""

from __future__ import annotations

import re
import secrets
import stat
import time
from collections.abc import Callable
from pathlib import Path
from typing import Final

from mailferret.approval._fs import open_private_dir
from mailferret.approval.errors import ApprovalError
from mailferret.approval.records import (
    DECISION_SUFFIX,
    PROPOSAL_SUFFIX,
    DecisionRecord,
    Proposal,
    StoredDecision,
    StoredProposal,
    decode_decision,
    decode_proposal,
    encode_decision,
    encode_proposal,
    require_id,
    sha256_hex,
)
from mailferret.limits import MAX_PROPOSAL_FILE_BYTES, PROPOSAL_LIFETIME_SECONDS

SWEEP_MARGIN_SECONDS: Final = 60
_NAME: Final = re.compile(r"[0-9a-f]{16}\.(?:proposal|decision)\.json(?:\.[0-9a-f]{16}\.tmp)?")


class ApprovalStore:
    """Files of `<data dir>/approvals/`. The server creates the directory; `approve` does not."""

    def __init__(self, directory: Path, *, clock: Callable[[], float] = time.time) -> None:
        self.directory = directory
        self._clock = clock

    def ensure_directory(self) -> None:
        """Create the directory with mode 0700 if absent, and check it."""
        directory = open_private_dir(self.directory, create=True)
        if directory is None:
            raise ApprovalError("directory")
        directory.close()

    def write_proposal(self, proposal: Proposal) -> str:
        """Write the proposal file, creating the directory; returns the SHA-256 of its bytes."""
        data = encode_proposal(proposal)
        self._write(proposal.id, PROPOSAL_SUFFIX, data, replace_existing=False, create=True)
        return sha256_hex(data)

    def read_proposal(self, proposal_id: str) -> StoredProposal | None:
        data = self._read(require_id(proposal_id), PROPOSAL_SUFFIX)
        return None if data is None else decode_proposal(data, expected_id=proposal_id)

    def write_decision(self, decision: DecisionRecord) -> None:
        """Write the decision file, replacing an earlier decision (a withdrawal)."""
        data = encode_decision(decision)
        self._write(decision.id, DECISION_SUFFIX, data, replace_existing=True, create=False)

    def read_decision(self, proposal_id: str) -> StoredDecision | None:
        data = self._read(require_id(proposal_id), DECISION_SUFFIX)
        return None if data is None else decode_decision(data, expected_id=proposal_id)

    def delete(self, proposal_id: str) -> None:
        """Remove both files of a proposal; a missing file is not an error."""
        require_id(proposal_id)
        directory = open_private_dir(self.directory, create=False)
        if directory is None:
            return
        with directory:
            for suffix in (PROPOSAL_SUFFIX, DECISION_SUFFIX):
                try:
                    directory.unlink(proposal_id + suffix)
                except FileNotFoundError:
                    pass
                except OSError:
                    raise ApprovalError("io") from None
            directory.verify()

    def sweep(self) -> int:
        """Remove matching files older than the proposal lifetime plus a margin; returns a count.

        Younger files and anything not matching the name pattern are left alone: another server
        process may hold them.
        """
        directory = open_private_dir(self.directory, create=False)
        if directory is None:
            return 0
        removed = 0
        horizon = self._clock() - (PROPOSAL_LIFETIME_SECONDS + SWEEP_MARGIN_SECONDS)
        with directory:
            for name in directory.listdir():
                if _NAME.fullmatch(name) is None:
                    continue
                try:
                    st = directory.lstat(name)
                    if stat.S_ISDIR(st.st_mode) or st.st_mtime >= horizon:
                        continue
                    directory.unlink(name)
                except FileNotFoundError:
                    continue
                except OSError:
                    continue
                removed += 1
            directory.verify()
        return removed

    def _read(self, proposal_id: str, suffix: str) -> bytes | None:
        directory = open_private_dir(self.directory, create=False)
        if directory is None:
            return None
        with directory:
            data = directory.read_file(proposal_id + suffix, MAX_PROPOSAL_FILE_BYTES)
            directory.verify()
        return data

    def _write(
        self, proposal_id: str, suffix: str, data: bytes, *, replace_existing: bool, create: bool
    ) -> None:
        directory = open_private_dir(self.directory, create=create)
        if directory is None:
            raise ApprovalError("directory")
        with directory:
            tmp = f"{proposal_id}{suffix}.{secrets.token_hex(8)}.tmp"
            directory.write_atomic(
                proposal_id + suffix, tmp, data, replace_existing=replace_existing
            )
            directory.verify()
