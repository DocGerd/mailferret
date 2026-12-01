"""Attachment metadata as ``get_message`` and the attachment tools show it (T-04, T-05).

Every string is mail-derived (untrusted). A filename is shown as a bare name: the declared one
may carry a path, and a path in a name read by a person or a client is a way to mislead them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final

from mailferret.content.invisible import strip_invisible
from mailferret.content.mime import PartInfo
from mailferret.content.truncate import truncate_chars
from mailferret.limits import Limits
from mailferret.query.errors import Note
from mailferret.query.message_text import Notes

_SEPARATORS: Final = re.compile(r"[/\\]+")


@dataclass(frozen=True, slots=True)
class AttachmentMeta:
    """Metadata of one attachment from BODYSTRUCTURE; ``size`` is the declared, encoded size."""

    section: str
    content_type: str
    size: int | None
    filename: str | None
    disposition: str | None
    content_id: str | None


def safe_filename(name: str, limits: Limits, notes: Notes, section: str) -> str | None:
    """The last path component of ``name`` without hidden characters, within `L-04`.

    A name that is only separators or dots is ``None``. Each change is noted on ``section``.
    """
    text, stripped = strip_invisible(name)
    if stripped:
        notes.add(Note("format_stripped", part=section))
    parts = [p for p in _SEPARATORS.split(text.strip()) if p.strip()]
    base = parts[-1].strip() if parts else ""
    if not base.strip("."):
        if text.strip():
            notes.add(Note("malformed", part=section))
        return None
    if base != text.strip():
        notes.add(Note("malformed", part=section))
    shown = truncate_chars(base, limits.max_header_value_chars)
    if shown.truncated:
        notes.add(Note("limit_exceeded", "L-04", part=section))
    return shown.text


def attachment_meta(part: PartInfo, limits: Limits, notes: Notes) -> AttachmentMeta:
    name = safe_filename(part.filename, limits, notes, part.section) if part.filename else None
    if part.stripped:
        notes.add(Note("format_stripped", part=part.section))
    return AttachmentMeta(
        part.section,
        part.content_type,
        part.size,
        name,
        part.disposition,
        part.content_id,
    )
