"""Proposal and decision documents (A§2.5.4): strict fields, canonical bytes, hash binding."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final, Literal, NoReturn

from mailferret.approval.errors import ApprovalError
from mailferret.limits import MAX_PROPOSAL_FILE_BYTES

type JsonValue = bool | int | float | str | list[JsonValue] | dict[str, JsonValue] | None
type JsonObject = dict[str, JsonValue]
DecisionValue = Literal["approved", "declined"]

FORMAT: Final = 1
PROPOSAL_SUFFIX: Final = ".proposal.json"
DECISION_SUFFIX: Final = ".decision.json"

_ID: Final = re.compile(r"[0-9a-f]{16}")
_DIGEST: Final = re.compile(r"[0-9a-f]{64}")
_OPERATION: Final = re.compile(r"[a-z][a-z0-9_]{0,63}")
_ACCOUNT: Final = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")
_TIME_FORMAT: Final = "%Y-%m-%dT%H:%M:%SZ"
_PROPOSAL_KEYS: Final = frozenset(
    {"format", "id", "operation", "account", "created_at", "expires_at", "targets", "preview"}
)
_DECISION_KEYS: Final = frozenset({"format", "id", "decision", "proposal_sha256", "decided_at"})


def is_valid_id(value: object) -> bool:
    return isinstance(value, str) and _ID.fullmatch(value) is not None


def new_id() -> str:
    return secrets.token_hex(8)


def require_id(value: object) -> str:
    if not isinstance(value, str) or _ID.fullmatch(value) is None:
        raise ApprovalError("invalid_id")
    return value


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def decision_binds(decision: DecisionRecord, proposal_sha256: str) -> bool:
    """True if the decision names exactly this proposal hash."""
    return hmac.compare_digest(decision.proposal_sha256.encode("ascii"), proposal_sha256.encode())


def format_time(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime(_TIME_FORMAT)


def _parse_time(value: object) -> datetime:
    if type(value) is not str:
        raise ApprovalError("fields")
    try:
        moment = datetime.strptime(value, _TIME_FORMAT).replace(tzinfo=UTC)
    except ValueError:
        raise ApprovalError("fields") from None
    if format_time(moment) != value:
        raise ApprovalError("fields")
    return moment


def _check_time(moment: object) -> None:
    if (
        not isinstance(moment, datetime)
        or moment.tzinfo is None
        or moment.utcoffset() is None
        or moment.microsecond
    ):
        raise ApprovalError("invalid_record")


@dataclass(frozen=True, slots=True)
class Proposal:
    id: str
    operation: str
    account: str
    created_at: datetime
    expires_at: datetime
    targets: JsonObject
    preview: JsonObject

    def __post_init__(self) -> None:
        if not is_valid_id(self.id):
            raise ApprovalError("invalid_id")
        if _OPERATION.fullmatch(self.operation) is None:
            raise ApprovalError("invalid_record")
        if _ACCOUNT.fullmatch(self.account) is None:
            raise ApprovalError("invalid_record")
        _check_time(self.created_at)
        _check_time(self.expires_at)
        if self.expires_at <= self.created_at:
            raise ApprovalError("invalid_record")


@dataclass(frozen=True, slots=True)
class DecisionRecord:
    id: str
    decision: DecisionValue
    proposal_sha256: str
    decided_at: datetime

    def __post_init__(self) -> None:
        if not is_valid_id(self.id):
            raise ApprovalError("invalid_id")
        if self.decision not in ("approved", "declined"):
            raise ApprovalError("invalid_record")
        if _DIGEST.fullmatch(self.proposal_sha256) is None:
            raise ApprovalError("invalid_record")
        _check_time(self.decided_at)


@dataclass(frozen=True, slots=True)
class StoredProposal:
    """A proposal read from disk with the bytes it was parsed from.

    `sha256` is the hash of `raw`; display and hash come from these bytes only.
    """

    proposal: Proposal
    sha256: str
    raw: bytes


@dataclass(frozen=True, slots=True)
class StoredDecision:
    decision: DecisionRecord
    raw: bytes


def _reject_constant(_name: str) -> NoReturn:
    raise ValueError("non-finite number")


def _canonical(document: dict[str, JsonValue]) -> bytes:
    try:
        text = json.dumps(
            document, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False
        )
    except (ValueError, TypeError, RecursionError):
        raise ApprovalError("malformed") from None
    data = text.encode("ascii")
    if len(data) > MAX_PROPOSAL_FILE_BYTES:
        raise ApprovalError("too_large")
    return data


def _load(data: bytes, keys: frozenset[str]) -> dict[str, JsonValue]:
    """Parse `data` and accept it only if it is exactly what `_canonical` would write."""
    if len(data) > MAX_PROPOSAL_FILE_BYTES:
        raise ApprovalError("too_large")
    try:
        parsed = json.loads(data.decode("utf-8"), parse_constant=_reject_constant)
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise ApprovalError("malformed") from None
    if type(parsed) is not dict:
        raise ApprovalError("malformed")
    document: dict[str, JsonValue] = parsed
    try:
        canonical = _canonical(document)
    except ApprovalError:
        raise ApprovalError("malformed") from None
    if canonical != data:
        raise ApprovalError("malformed")
    if document.get("format") != FORMAT or type(document.get("format")) is not int:
        raise ApprovalError("format")
    if document.keys() != keys:
        raise ApprovalError("fields")
    return document


def _text(document: dict[str, JsonValue], key: str) -> str:
    value = document[key]
    if type(value) is not str:
        raise ApprovalError("fields")
    return value


def _object(document: dict[str, JsonValue], key: str) -> JsonObject:
    value = document[key]
    if type(value) is not dict:
        raise ApprovalError("fields")
    return value


@contextmanager
def _document_errors() -> Iterator[None]:
    """A field that fails the record's own validation is a bad document."""
    try:
        yield
    except ApprovalError as error:
        if error.reason == "invalid_record":
            raise ApprovalError("fields") from None
        if error.reason == "invalid_id":
            raise ApprovalError("id_mismatch") from None
        raise


def encode_proposal(proposal: Proposal) -> bytes:
    return _canonical(
        {
            "format": FORMAT,
            "id": proposal.id,
            "operation": proposal.operation,
            "account": proposal.account,
            "created_at": format_time(proposal.created_at),
            "expires_at": format_time(proposal.expires_at),
            "targets": proposal.targets,
            "preview": proposal.preview,
        }
    )


def decode_proposal(data: bytes, *, expected_id: str) -> StoredProposal:
    expected = require_id(expected_id)
    document = _load(data, _PROPOSAL_KEYS)
    with _document_errors():
        proposal = Proposal(
            id=_text(document, "id"),
            operation=_text(document, "operation"),
            account=_text(document, "account"),
            created_at=_parse_time(document["created_at"]),
            expires_at=_parse_time(document["expires_at"]),
            targets=_object(document, "targets"),
            preview=_object(document, "preview"),
        )
    if proposal.id != expected:
        raise ApprovalError("id_mismatch")
    return StoredProposal(proposal, sha256_hex(data), data)


def encode_decision(decision: DecisionRecord) -> bytes:
    return _canonical(
        {
            "format": FORMAT,
            "id": decision.id,
            "decision": decision.decision,
            "proposal_sha256": decision.proposal_sha256,
            "decided_at": format_time(decision.decided_at),
        }
    )


def decode_decision(data: bytes, *, expected_id: str) -> StoredDecision:
    expected = require_id(expected_id)
    document = _load(data, _DECISION_KEYS)
    text = _text(document, "decision")
    if text not in ("approved", "declined"):
        raise ApprovalError("fields")
    value: DecisionValue = "approved" if text == "approved" else "declined"
    with _document_errors():
        decision = DecisionRecord(
            id=_text(document, "id"),
            decision=value,
            proposal_sha256=_text(document, "proposal_sha256"),
            decided_at=_parse_time(document["decided_at"]),
        )
    if decision.id != expected:
        raise ApprovalError("id_mismatch")
    return StoredDecision(decision, data)
