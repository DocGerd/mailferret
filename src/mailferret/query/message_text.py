"""Headers and body text of one message as bounded, cleaned strings (A§3 steps 7-8, T-04, T-05).

Every string returned is mail-derived (untrusted). Truncation comes last: the part is decoded,
its hidden and format characters are removed, and only then is it cut at ``max_chars``, so the
cut counts what the reader would see. Notes use the fixed vocabulary of ``query.errors``.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from itertools import islice
from typing import Final

from mailferret.content.charset import decode_text
from mailferret.content.headers import decode_header_value, format_address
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
    strip_body_text,
)
from mailferret.content.mime import Note as ContentNote
from mailferret.content.mime import PartInfo, decode_transfer
from mailferret.content.truncate import truncate_chars
from mailferret.limits import Limits
from mailferret.query.errors import Note, NoteKind
from mailferret.query.guarded import guarded_getaddresses

_PARTS: Final[dict[str, NoteKind]] = {
    "malformed": "malformed",
    "part_failed": "part_failed",
    "charset_fallback": "charset_fallback",
    "unsupported": "unsupported",
    "extra_text": "extra_text",
    "format_stripped": "format_stripped",
    "memory_cap_unavailable": "memory_cap_unavailable",
}
_HTML: Final[dict[str, NoteKind]] = {
    NOTE_HIDDEN: "hidden_content_removed",
    NOTE_STRUCTURE: "html_structure_removed",
    NOTE_COMMENTS: "html_comments_removed",
    NOTE_FORMAT: "format_stripped",
    NOTE_PARSE_FAILED: "part_failed",
    NOTE_NESTING: "html_nesting_limit",
}
_HTML_LIMITS: Final = {NOTE_LIMIT_PART: "L-02", NOTE_LIMIT_BODY: "L-03"}


class Notes:
    """An ordered list of notes without repeats."""

    def __init__(self) -> None:
        self.items: list[Note] = []

    def add(self, note: Note) -> None:
        if note not in self.items:
            self.items.append(note)

    def extend(self, notes: Iterable[Note]) -> None:
        for note in notes:
            self.add(note)

    def content(self, notes: Iterable[ContentNote]) -> None:
        """Add ``content.mime`` notes; the one-per-part ``extra_text`` notes become a single one."""
        for note in notes:
            mapped = content_note(note)
            self.add(Note("extra_text") if mapped.kind == "extra_text" else mapped)


def content_note(note: ContentNote) -> Note:
    """A ``content.mime`` note in the query vocabulary; an unknown kind reads as unsupported."""
    if note.kind == "limit_exceeded":
        return Note("limit_exceeded", note.limit, part=note.part)
    return Note(_PARTS.get(note.kind, "unsupported"), part=note.part)


def _html_note(text: str, section: str) -> Note:
    if text in _HTML_LIMITS:
        return Note("limit_exceeded", _HTML_LIMITS[text], part=section)
    return Note(_HTML.get(text, "unsupported"), part=section)


@dataclass(frozen=True, slots=True)
class Rendered:
    """``text`` is ``None`` when the part could not be rendered."""

    text: str | None
    truncated: bool


def render_part(
    part: PartInfo, data: bytes, *, partial: bool, max_chars: int, limits: Limits, notes: Notes
) -> Rendered:
    """Decode one fetched text part; ``partial`` says the fetch was cut at its range."""
    cut_input = len(data) > limits.max_part_bytes
    incomplete = partial or cut_input
    if incomplete:
        notes.add(Note("limit_exceeded", "L-02", part=part.section))
    data = data[: limits.max_part_bytes]
    raw = decode_transfer(data, part.encoding, partial=incomplete)
    if raw is None:
        notes.add(Note("unsupported", part=part.section))
        raw = data
    if part.content_type == "text/html":
        html = html_to_text(raw, part.charset, partial=incomplete, limits=limits)
        notes.extend(_html_note(n, part.section) for n in html.notes)
        if NOTE_PARSE_FAILED in html.notes:
            return Rendered(None, incomplete)
        text, body_cut = html.text, html.truncated
    else:
        decoded = decode_text(raw, part.charset, partial=incomplete, limits=limits)
        if decoded.fallback:
            notes.add(Note("charset_fallback", part=part.section))
        plain = strip_body_text(decoded.text, limits)
        notes.extend(_html_note(n, part.section) for n in plain.notes)
        text, body_cut = plain.text, plain.truncated
    final = truncate_chars(text, max_chars)
    return Rendered(final.text, incomplete or body_cut or final.truncated)


# --- headers ----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Parts:
    name: str
    route: None
    mailbox: str
    host: str


def _limit(notes: Notes, limit: str) -> None:
    notes.add(Note("limit_exceeded", limit))


def _cleaned(text: str, truncated: bool, stripped: bool, notes: Notes) -> str:
    """The text of one header string; a cut or a removal of format characters is noted."""
    if truncated:
        _limit(notes, "L-04")
    if stripped:
        notes.add(Note("format_stripped"))
    return text


def header_text(values: list[bytes] | None, limits: Limits, notes: Notes) -> str | None:
    """The first value of a header, unfolded, decoded and bounded."""
    if not values:
        return None
    decoded = decode_header_value(values[0], limits)
    return _cleaned(decoded.text, decoded.truncated, decoded.stripped, notes)


def header_addresses(values: list[bytes] | None, limits: Limits, notes: Notes) -> tuple[str, ...]:
    """Display forms of up to `L-31` addresses over up to `L-30` values; a cut is noted.

    At most `L-31` addresses are formatted. A value the address parser rejects or fails on is
    shown as decoded text.
    """
    out: list[str] = []
    wanted = values or []
    if len(wanted) > limits.max_header_values:
        _limit(notes, "L-30")
    for value in wanted[: limits.max_header_values]:
        if len(value) > limits.max_header_bytes:
            _limit(notes, "L-05")
        text = value[: limits.max_header_bytes].decode("utf-8", errors="replace")
        pairs = guarded_getaddresses(text)
        if pairs is None or any(not address for _, address in pairs):
            if pairs is None:
                notes.add(Note("malformed"))
            shown = decode_header_value(value, limits)
            entries = [_cleaned(shown.text, shown.truncated, shown.stripped, notes)]
            more = False
        else:
            room = limits.max_header_addresses - len(out)
            entries = [_format(n, a, limits, notes) for n, a in islice(pairs, max(room, 0))]
            more = len(pairs) > max(room, 0)
        for entry in entries:
            if len(out) >= limits.max_header_addresses:
                _limit(notes, "L-31")
                return tuple(out)
            if entry:
                out.append(entry)
        if more:
            _limit(notes, "L-31")
            return tuple(out)
    return tuple(out)


def _format(name: str, address: str, limits: Limits, notes: Notes) -> str:
    mailbox, sep, host = address.rpartition("@")
    formatted = format_address(_Parts(name, None, mailbox, host), limits) if sep else None
    if formatted is not None:
        shown = truncate_chars(formatted.display, limits.max_header_value_chars)
        return _cleaned(
            shown.text, formatted.truncated or shown.truncated, formatted.stripped, notes
        )
    decoded = decode_header_value(address, limits)
    return _cleaned(decoded.text, decoded.truncated, decoded.stripped, notes)


def header_flags(raw: object, limits: Limits, notes: Notes) -> tuple[str, ...]:
    """The decoded flag names; a cut or a removal of format characters is noted."""
    if not isinstance(raw, tuple | list):
        return ()
    decoded = [decode_header_value(f, limits) for f in raw if isinstance(f, bytes | str)]
    for flag in decoded:
        if flag.truncated:
            notes.add(Note("limit_exceeded", "L-04"))
        if flag.stripped:
            notes.add(Note("format_stripped"))
    return tuple(flag.text for flag in decoded)
