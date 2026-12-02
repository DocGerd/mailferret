"""The untrusted-content envelope (A§2.4, T-04).

Escaping is the guarantee: no run of three ``<`` survives in rendered content (every ``<`` of such
a run becomes U+2039, so a forged closer shows as three U+2039 before ``END_UNTRUSTED``), so content
cannot open or close a block whatever nonce it guesses. A run is judged on the normalized view: the
compatibility forms of ``<`` (U+FE64, U+FF1C) count, and invisible or unrendered characters
between them (``is_ignorable``) do not break it. The returned text is not folded; only the ``<``
of such a run are replaced. The nonce only pairs the delimiter lines.

Control characters never reach either channel: ``Untrusted`` replaces C0, C1, DEL, U+2028 and
U+2029 with U+FFFD. Multi-line kinds keep TAB and LF (CRLF and lone CR become LF).
"""

from __future__ import annotations

import re
import secrets
from typing import Final, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator

from mailferret.content.invisible import is_ignorable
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
_LESS_THAN: Final = re.compile("[<\ufe64\uff1c]")
_RUN_LENGTH: Final = 3
_REPLACEMENT: Final = "\u2039"
_MULTILINE: Final = frozenset({"body", "attachment_text"})
_CONTROLS: Final = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")
_CONTROLS_KEEPING_LINES: Final = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u2028\u2029]")
_LINE_END: Final = re.compile(r"\r\n?")
_CONTROL_REPLACEMENT: Final = "\ufffd"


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

    @field_validator("text", mode="after")
    @classmethod
    def _no_controls(cls, value: str, info: ValidationInfo) -> str:
        return strip_controls(value, multiline=info.data.get("kind") in _MULTILINE)


def strip_controls(text: str, *, multiline: bool) -> str:
    """``text`` with every control character replaced by U+FFFD; a multi-line text keeps TAB and
    LF, with CRLF and lone CR read as LF."""
    if multiline:
        return _CONTROLS_KEEPING_LINES.sub(_CONTROL_REPLACEMENT, _LINE_END.sub("\n", text))
    return _CONTROLS.sub(_CONTROL_REPLACEMENT, text)


def new_nonce() -> str:
    """A fresh 96-bit nonce as 24 hex digits, one per response."""
    return secrets.token_hex(NONCE_BITS // 8)


def _run_members(text: str) -> list[int]:
    """Indexes of every ``<`` (or compatibility form) in a chain of three or more that only
    ignorable characters separate."""
    members: list[int] = []
    chain: list[int] = []
    for match in _LESS_THAN.finditer(text):
        start = match.start()
        if chain and not all(map(is_ignorable, text[chain[-1] + 1 : start])):
            if len(chain) >= _RUN_LENGTH:
                members.extend(chain)
            chain = []
        chain.append(start)
    if len(chain) >= _RUN_LENGTH:
        members.extend(chain)
    return members


def escape(text: str) -> str:
    """Turn every ``<`` of a run of three or more into U+2039, judged on the normalized view, so
    no run of three ``<`` remains on it; the text is otherwise unchanged."""
    members = _run_members(text)
    if not members:
        return text
    chars = list(text)
    for index in members:
        chars[index] = _REPLACEMENT
    out = "".join(chars)
    if _run_members(out):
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
