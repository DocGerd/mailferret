"""The untrusted-content envelope (A§2.4, T-04).

Escaping is the guarantee: no run of three ``<`` survives in rendered content, so content cannot
open or close a block whatever nonce it guesses. The nonce only pairs the delimiter lines.
"""

from __future__ import annotations

import re
import secrets
from typing import Final, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, field_validator

from mailferret.server.models import ResultNote

UntrustedKind = Literal[
    "body",
    "subject",
    "address",
    "display_name",
    "header",
    "attachment_name",
    "attachment_text",
    "folder_name",
]
UNTRUSTED_KINDS: Final[frozenset[str]] = frozenset(get_args(UntrustedKind))

NONCE_BITS: Final = 96
_NONCE: Final = re.compile(r"[0-9a-f]{24}")
_OPENER: Final = re.compile(r"<(?=<<)")
_REPLACEMENT: Final = "\u2039"
_FORBIDDEN_RUN: Final = "<<<"


class Untrusted(BaseModel):
    """A string that originates from a message or the server."""

    model_config = ConfigDict(extra="forbid")

    untrusted: Literal[True] = True
    kind: UntrustedKind
    text: str
    truncated: bool = False
    notes: list[ResultNote] = Field(default_factory=list)

    @field_validator("text", mode="before")
    @classmethod
    def _encodable(cls, value: object) -> object:
        if isinstance(value, str):
            return value.encode("utf-8", errors="replace").decode("utf-8")
        return value


def new_nonce() -> str:
    """A fresh 96-bit nonce as 24 hex digits, one per response."""
    return secrets.token_hex(NONCE_BITS // 8)


def escape(text: str) -> str:
    """Turn every ``<`` followed by ``<<`` into U+2039 so no run of three ``<`` remains."""
    out = _OPENER.sub(_REPLACEMENT, text)
    if _FORBIDDEN_RUN in out:
        raise RuntimeError("escaping left a delimiter run")
    return out


def check_nonce(nonce: str) -> str:
    if not _NONCE.fullmatch(nonce):
        raise ValueError("nonce must be 24 lowercase hex digits")
    return nonce


def render_block(kind: str, text: str, nonce: str) -> str:
    """Render ``text`` as one delimited block."""
    if kind not in UNTRUSTED_KINDS:
        raise ValueError("unknown untrusted kind")
    check_nonce(nonce)
    return (
        f"<<<MAILFERRET_UNTRUSTED kind={kind} id={nonce}>>>\n"
        f"{escape(text)}\n"
        f"<<<END_UNTRUSTED id={nonce}>>>"
    )
