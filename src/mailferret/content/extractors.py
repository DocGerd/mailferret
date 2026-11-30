"""Attachment text extractors keyed by MIME type (A§2, T-06).

Every extractor takes the part as fetched (transfer-encoded) and returns a :class:`DecodedPart`
within the same byte and char limits; one failing part costs a note, never the message. Every
result goes through the cleaner of body text (``invisible.clean_text``: control characters,
``Cf`` and other invisibles) and a change is noted as ``format_stripped``. The registry covers
PDF, plain text and HTML.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import replace
from types import MappingProxyType
from typing import Final

from mailferret.content.html import (
    NOTE_COMMENTS,
    NOTE_FORMAT,
    NOTE_HIDDEN,
    NOTE_LIMIT_BODY,
    NOTE_LIMIT_PART,
    NOTE_NESTING,
    NOTE_PARSE_FAILED,
    NOTE_STRUCTURE,
    html_to_text,
)
from mailferret.content.invisible import clean_text
from mailferret.content.mime import (
    DecodedPart,
    Note,
    NoteKind,
    PartInfo,
    decode_part,
    decode_transfer,
)
from mailferret.content.pdf_host import extract_pdf
from mailferret.content.truncate import truncate_chars
from mailferret.limits import Limits

_DEFAULT_LIMITS: Final = Limits()

_HTML_NOTES: Final[Mapping[str, Note]] = MappingProxyType(
    {
        NOTE_HIDDEN: Note("hidden_content_removed"),
        NOTE_STRUCTURE: Note("html_structure_removed"),
        NOTE_COMMENTS: Note("html_comments_removed"),
        NOTE_FORMAT: Note("format_stripped"),
        NOTE_PARSE_FAILED: Note("part_failed"),
        NOTE_NESTING: Note("html_nesting_limit"),
        NOTE_LIMIT_PART: Note("limit_exceeded", "L-02"),
        NOTE_LIMIT_BODY: Note("limit_exceeded", "L-03"),
    }
)

Extractor = Callable[[PartInfo, bytes, Limits], DecodedPart]


def _sanitize(result: DecodedPart) -> DecodedPart:
    if result.text is None:
        return result
    text, changed = clean_text(result.text)
    if not changed:
        return result
    note = Note("format_stripped", part=result.section)
    return replace(result, text=text, notes=(*result.notes, note))


def _failed(part: PartInfo, *notes: Note) -> DecodedPart:
    return DecodedPart(part.section, None, None, False, notes)


def extract_plain(part: PartInfo, data: bytes, limits: Limits) -> DecodedPart:
    return decode_part(part, data, limits=limits)


def extract_pdf_part(part: PartInfo, data: bytes, limits: Limits) -> DecodedPart:
    raw = decode_transfer(data, part.encoding)
    if raw is None:
        return _failed(part, Note("unsupported", part=part.section))
    result = extract_pdf(raw, limits)
    notes = tuple(Note(n.kind, n.limit, part.section) for n in result.notes)
    text = None if result.text is None else truncate_chars(result.text, limits.max_body_chars).text
    return DecodedPart(part.section, text, None, result.truncated, notes)


def extract_html(part: PartInfo, data: bytes, limits: Limits) -> DecodedPart:
    notes: list[Note] = []

    def add(kind: NoteKind, limit: str | None = None) -> None:
        note = Note(kind, limit, part.section)
        if note not in notes:
            notes.append(note)

    incomplete = len(data) > limits.max_part_bytes
    if incomplete:
        add("limit_exceeded", "L-02")
    data = data[: limits.max_part_bytes]
    raw = decode_transfer(data, part.encoding, partial=incomplete)
    if raw is None:
        add("unsupported")
        raw = data
    html = html_to_text(raw, part.charset, partial=incomplete, limits=limits)
    for name in html.notes:
        known = _HTML_NOTES.get(name, Note("unsupported"))
        add(known.kind, known.limit)
    if NOTE_PARSE_FAILED in html.notes:
        return DecodedPart(part.section, None, None, incomplete, tuple(notes))
    text = truncate_chars(html.text, limits.max_body_chars)
    truncated = incomplete or html.truncated or text.truncated
    return DecodedPart(part.section, text.text, None, truncated, tuple(notes))


DEFAULT_EXTRACTORS: Final[Mapping[str, Extractor]] = MappingProxyType(
    {
        "application/pdf": extract_pdf_part,
        "text/plain": extract_plain,
        "text/html": extract_html,
    }
)


def extract_text(
    part: PartInfo,
    data: bytes,
    limits: Limits = _DEFAULT_LIMITS,
    *,
    extractors: Mapping[str, Extractor] = DEFAULT_EXTRACTORS,
) -> DecodedPart:
    """Text of one attachment, from the extractor for its MIME type; never raises."""
    try:
        extractor = extractors.get(part.content_type.lower())
        if extractor is None:
            return _failed(part, Note("unsupported", part=part.section))
        if len(data) > limits.max_attachment_bytes:
            return _failed(part, Note("limit_exceeded", "L-08", part.section))
        return _sanitize(extractor(part, data, limits))
    except Exception:  # per-part fault isolation
        return _failed(part, Note("part_failed", part=part.section))
