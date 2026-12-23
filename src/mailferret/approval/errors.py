"""The one error type of the approval channel: a fixed reason code, never file content."""

from __future__ import annotations

from typing import Literal

Reason = Literal[
    "invalid_id",
    "directory",
    "not_regular",
    "owner",
    "mode",
    "too_large",
    "malformed",
    "format",
    "fields",
    "id_mismatch",
    "exists",
    "changed",
    "io",
    "invalid_record",
]


class ApprovalError(Exception):
    """A refused or failed read, write or audit append. `reason` is safe to log and show."""

    def __init__(self, reason: Reason) -> None:
        super().__init__(reason)
        self.reason: Reason = reason
