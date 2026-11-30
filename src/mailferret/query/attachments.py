"""``list_attachments`` and ``get_attachment_text``: metadata first, text only on request (R§3).

Both read the same BODYSTRUCTURE as ``get_message`` and pick attachments the same way, so a
section means the same part in all three tools. Unlike ``get_message`` they do not fall back to
the whole message when the structure is unusable: that is noted (listing) or a server error.

A section comes from the model: it is matched against the parsed structure and only the
structure's own string is sent to the server. The size is checked before any download (`L-08`),
the one FETCH is ``BODY.PEEK`` of that part with the literal cap enforced on read, and extraction
runs in its own try block, a PDF in the worker (`L-09`, `L-10`) for no longer than the whole
call has left (`L-13`). Nothing here sets ``\\Seen``.
Text and names in the results are mail-derived (untrusted).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final

from mailferret.content.extractors import DEFAULT_EXTRACTORS, Extractor, extract_text
from mailferret.content.mime import (
    MimeTree,
    PartInfo,
    attachment_fetchable,
    parse_bodystructure,
    select_body,
)
from mailferret.content.mime import list_attachments as list_parts
from mailferret.content.truncate import truncate_chars
from mailferret.imap import LiteralItem, ReadOnlySession
from mailferret.limits import Limits
from mailferret.query.attachment_meta import AttachmentMeta, attachment_meta
from mailferret.query.deadline import Deadline
from mailferret.query.errors import Note, QueryError
from mailferret.query.fetch import batch_size, fetch_batched
from mailferret.query.folders import OpenFolder, open_message_folder
from mailferret.query.message_text import Notes, render_part

STRUCTURE_ITEMS: Final = ["RFC822.SIZE", "BODYSTRUCTURE"]
_NUMBER: Final = re.compile(r"[1-9][0-9]{0,5}")
_HTML: Final = "text/html"


@dataclass(frozen=True, slots=True)
class AttachmentList:
    """``total`` counts every attachment; ``items`` are at most `L-18` of them."""

    folder: OpenFolder
    uid: int
    items: tuple[AttachmentMeta, ...]
    total: int
    truncated: bool
    notes: tuple[Note, ...]


@dataclass(frozen=True, slots=True)
class AttachmentText:
    """``text`` is ``None`` when none could be extracted; ``notes`` say why. ``truncated`` covers
    the text only."""

    folder: OpenFolder
    uid: int
    attachment: AttachmentMeta
    text: str | None
    truncated: bool
    notes: tuple[Note, ...]


def _is_section(section: object, limits: Limits) -> bool:
    """A dotted path of at most `L-06` positive numbers: what a BODYSTRUCTURE section can be."""
    if type(section) is not str:
        return False
    numbers = section.split(".")
    return len(numbers) <= limits.max_mime_depth and all(_NUMBER.fullmatch(n) for n in numbers)


def _structure(session: ReadOnlySession, uid: int, limits: Limits) -> MimeTree | None:
    """The parsed structure, or ``None`` if the server's answer could not be used."""
    got = fetch_batched(session, [uid], STRUCTURE_ITEMS, None, limits)
    if got.skipped:
        raise QueryError("limit_exceeded", "L-26")
    if uid in got.failed:
        return None
    fields = got.data.get(uid)
    if fields is None:
        raise QueryError("not_found")
    tree = parse_bodystructure(fields.get(b"BODYSTRUCTURE"), limits)
    return tree if tree.usable else None


def list_attachments(
    session: ReadOnlySession,
    folder: str,
    uid: int,
    uidvalidity: int,
    limits: Limits | None = None,
    deadline: Deadline | None = None,
) -> AttachmentList:
    """The attachments of message ``uid``, at most `L-18`; nothing is downloaded.

    A structure the server sent in a form that cannot be read lists nothing and says so, and so
    does a call whose `L-13` budget is near before the structure is asked for.
    """
    limits = limits or Limits()
    deadline = deadline or Deadline.from_limits(limits)
    info = open_message_folder(session, folder, uid, uidvalidity, limits)
    notes = Notes()
    if deadline.near():
        notes.add(Note("limit_exceeded", "L-13"))
        return AttachmentList(info, uid, (), 0, True, tuple(notes.items))
    tree = _structure(session, uid, limits)
    if tree is None:
        notes.add(Note("unusable_structure"))
        return AttachmentList(info, uid, (), 0, True, tuple(notes.items))
    selection = select_body(tree, limits)
    notes.content((*tree.notes, *selection.notes))
    listing = list_parts(tree, selection.part, limits)
    notes.content(listing.notes)
    items = tuple(attachment_meta(p, limits, notes) for p in listing.items)
    return AttachmentList(info, uid, items, listing.total, listing.truncated, tuple(notes.items))


def _fetch_part(
    session: ReadOnlySession, uid: int, part: PartInfo, limits: Limits, notes: Notes
) -> bytes | None:
    """The part's encoded bytes, or ``None`` with a note if they cannot be used.

    A range answer imapclient cannot read is asked again whole only for a part whose declared
    size fits `L-08`; the literal cap holds on read either way. A part that fills the cap and
    is not declared to be exactly that big is longer than `L-08`.
    """
    cap = limits.max_attachment_bytes
    section = part.section
    if batch_size(limits, LiteralItem.ATTACHMENT) == 0:
        notes.add(Note("limit_exceeded", "L-26", part=section))
        return None
    ranged = f"BODY.PEEK[{section}]<0.{cap}>"
    got = fetch_batched(session, [uid], [ranged], LiteralItem.ATTACHMENT, limits)
    data = _literal(got.data.get(uid, {}), f"BODY[{section}]<0>".encode())
    if data is None and uid in got.failed and part.size is not None and part.size <= cap:
        got = fetch_batched(
            session, [uid], [f"BODY.PEEK[{section}]"], LiteralItem.ATTACHMENT, limits
        )
        data = _literal(got.data.get(uid, {}), f"BODY[{section}]".encode())
    if data is None:
        notes.add(Note("unreadable", part=section))
        return None
    if len(data) > cap or (len(data) == cap and part.size != cap):
        notes.add(Note("limit_exceeded", "L-08", part=section))
        return None
    return data


def _literal(fields: dict[bytes, Any], key: bytes) -> bytes | None:
    for name, value in fields.items():
        if isinstance(name, bytes) and name.upper() == key and isinstance(value, bytes):
            return value
    return None


def _text(
    part: PartInfo,
    data: bytes,
    cap: int,
    limits: Limits,
    notes: Notes,
    extractors: Mapping[str, Extractor],
) -> tuple[str | None, bool]:
    """Extracted text cut at ``cap`` characters, and whether anything was cut."""
    if part.content_type == _HTML:
        try:
            rendered = render_part(
                part, data, partial=False, max_chars=cap, limits=limits, notes=notes
            )
        except Exception:  # per-part fault isolation: hostile bytes can fail any codec
            notes.add(Note("part_failed", part=part.section))
            return None, False
        return rendered.text, rendered.truncated
    decoded = extract_text(part, data, limits, extractors=extractors)
    notes.content(decoded.notes)
    if decoded.text is None:
        return None, False
    shown = truncate_chars(decoded.text, cap)
    if shown.truncated:
        notes.add(Note("limit_exceeded", "L-03", part=part.section))
    return shown.text, decoded.truncated or shown.truncated


def get_attachment_text(
    session: ReadOnlySession,
    folder: str,
    uid: int,
    uidvalidity: int,
    section: str,
    limits: Limits | None = None,
    *,
    max_chars: int | None = None,
    deadline: Deadline | None = None,
    extractors: Mapping[str, Extractor] = DEFAULT_EXTRACTORS,
) -> AttachmentText:
    """The text of attachment ``section`` of message ``uid``: PDF, plain text and HTML.

    ``max_chars`` is clamped to `L-03`. A section that is not an attachment of the message is
    ``not_found``. Any other type, an attachment over `L-08` and an extraction that fails give
    no text and a note: the metadata is still returned.
    """
    limits = limits or Limits()
    deadline = deadline or Deadline.from_limits(limits)
    if not _is_section(section, limits):
        raise QueryError("invalid_input", detail="section")
    if max_chars is not None and (type(max_chars) is not int or max_chars < 1):
        raise QueryError("invalid_input", detail="max_chars")
    cap = limits.max_body_chars if max_chars is None else min(max_chars, limits.max_body_chars)
    info = open_message_folder(session, folder, uid, uidvalidity, limits)
    tree = _structure(session, uid, limits)
    if tree is None:
        raise QueryError("server_error")
    part = next((p for p in tree.parts if p.section == section and p.is_attachment), None)
    if part is None:
        raise QueryError("not_found")
    notes = Notes()
    meta = attachment_meta(part, limits, notes)
    text: str | None = None
    truncated = False
    if not attachment_fetchable(part, limits):
        notes.add(Note("limit_exceeded", "L-08", part=part.section))
    elif part.content_type not in _extractable(extractors):
        notes.add(Note("unsupported", part=part.section))
    elif deadline.near():
        notes.add(Note("limit_exceeded", "L-13", part=part.section))
    else:
        data = _fetch_part(session, uid, part, limits, notes)
        if data is not None:
            seconds = min(limits.pdf_worker_seconds, int(deadline.remaining()))
            if seconds < 1:
                notes.add(Note("limit_exceeded", "L-13", part=part.section))
            else:
                bounded = limits.model_copy(update={"pdf_worker_seconds": seconds})
                text, truncated = _text(part, data, cap, bounded, notes, extractors)
    return AttachmentText(info, uid, meta, text, truncated, tuple(notes.items))


def _extractable(extractors: Mapping[str, Extractor]) -> frozenset[str]:
    return frozenset({*extractors, _HTML})
