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

from mailferret.content.html import NOTE_PARSE_FAILED, html_to_text
from mailferret.content.html_notes import HTML_NOTES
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
from mailferret.content.precut import precut
from mailferret.content.truncate import truncate_chars
from mailferret.limits import Limits

_DEFAULT_LIMITS: Final = Limits()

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


def extract_html(
    part: PartInfo, data: bytes, limits: Limits, expired: Callable[[], bool] | None = None
) -> DecodedPart:
    notes: list[Note] = []

    def add(kind: NoteKind, limit: str | None = None) -> None:
        note = Note(kind, limit, part.section)
        if note not in notes:
            notes.append(note)

    cut = precut(part, data, limits)
    incomplete = cut.incomplete
    if incomplete:
        add("limit_exceeded", "L-02")
    if cut.undecodable:
        add("unsupported")
    raw = cut.raw
    html = html_to_text(raw, part.charset, partial=incomplete, limits=limits, expired=expired)
    for name in html.notes:
        known = HTML_NOTES.get(name, Note("unsupported"))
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
    expired: Callable[[], bool] | None = None,
) -> DecodedPart:
    """Text of one attachment, from the extractor for its MIME type; never raises.

    ``expired`` is the caller's L-13 deadline; only the HTML extractor looks at it.
    """
    try:
        extractor = extractors.get(part.content_type.lower())
        if extractor is None:
            return _failed(part, Note("unsupported", part=part.section))
        if len(data) > limits.max_attachment_bytes:
            return _failed(part, Note("limit_exceeded", "L-08", part.section))
        if extractor is extract_html:
            return _sanitize(extract_html(part, data, limits, expired))
        return _sanitize(extractor(part, data, limits))
    except Exception:  # per-part fault isolation
        return _failed(part, Note("part_failed", part=part.section))
