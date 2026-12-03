"""The untrusted-content envelope (A§2.4, T-04).

Escaping is the guarantee: no run of three ``<`` survives in rendered content (every ``<`` of such
a run becomes U+2039, so a forged closer shows as three U+2039 before ``END_UNTRUSTED``), so content
cannot open or close a block whatever nonce it guesses. A run is judged on the normalized view:
the forms of ``<`` that decompose to it (U+FE64, U+FF1C, U+226E) count, and invisible or unrendered
characters between them (``is_ignorable``) do not break it. The returned text is not folded; only
the ``<`` of such a run are replaced. The nonce only pairs the delimiter lines.

Control characters never reach either channel: ``Untrusted`` replaces C0, C1, DEL, U+2028 and
U+2029 with U+FFFD. Multi-line kinds keep TAB and LF (CRLF and lone CR become LF).
"""

from __future__ import annotations

import re
import secrets
from itertools import islice
from typing import Final, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator

from mailferret.content.invisible import is_ignorable
from mailferret.limits import ENVELOPE_CLASS_ENTRIES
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
_LESS_THAN_CLASS: Final = "[<\u226e\ufe64\uff1c]"
_LESS_THAN: Final = re.compile(_LESS_THAN_CLASS)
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


class _Classes(dict[int, str]):
    """``str.translate`` table that classifies each code point on first sight: ``<`` for a form of
    ``<``, NUL for an ignorable character (``is_ignorable``), ``a`` for anything else. Every value
    is one character, so a translated text keeps the indexes of the original. It holds at most
    ``ENVELOPE_CLASS_ENTRIES`` entries (L-89) and is emptied when full. Eviction only drops a
    cache: a missing entry is recomputed by the same pure function, never assumed."""

    def __missing__(self, code: int) -> str:
        char = chr(code)
        kind = "<" if char in _LESS_THAN_CHARS else "\x00" if is_ignorable(char) else "a"
        if len(self) >= ENVELOPE_CLASS_ENTRIES:
            self.clear()
        self[code] = kind
        return kind


_LESS_THAN_CHARS: Final = frozenset("<\u226e\ufe64\uff1c")
_CLASSES: Final = _Classes()
_CHAIN: Final = re.compile("<(?:\x00*+<){2,}")
_REPLACE: Final = dict.fromkeys(map(ord, _LESS_THAN_CHARS), _REPLACEMENT)
_MIN_RUN: Final = 3


def escape(text: str) -> str:
    """Turn every ``<`` of a run of three or more into U+2039, judged on the normalized view, so
    no run of three ``<`` remains on it; the text is otherwise unchanged."""
    if sum(1 for _ in islice(_LESS_THAN.finditer(text), _MIN_RUN)) < _MIN_RUN:
        return text
    classes = text.translate(_CLASSES)
    out: list[str] = []
    last = 0
    for run in _CHAIN.finditer(classes):
        out.append(text[last : run.start()])
        out.append(text[run.start() : run.end()].translate(_REPLACE))
        last = run.end()
    out.append(text[last:])
    return "".join(out)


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
