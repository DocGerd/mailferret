"""Proposal and decision files and the audit log (A§2.5.4, A§2.5.7)."""

from __future__ import annotations

from mailferret.approval.audit import AuditLog, AuditRecord, escape_folder
from mailferret.approval.errors import ApprovalError, Reason
from mailferret.approval.records import (
    DecisionRecord,
    DecisionValue,
    JsonObject,
    JsonValue,
    Proposal,
    StoredDecision,
    StoredProposal,
    decision_binds,
    is_valid_id,
    new_id,
)
from mailferret.approval.store import ApprovalStore

__all__ = [
    "ApprovalError",
    "ApprovalStore",
    "AuditLog",
    "AuditRecord",
    "DecisionRecord",
    "DecisionValue",
    "JsonObject",
    "JsonValue",
    "Proposal",
    "Reason",
    "StoredDecision",
    "StoredProposal",
    "decision_binds",
    "escape_folder",
    "is_valid_id",
    "new_id",
]
