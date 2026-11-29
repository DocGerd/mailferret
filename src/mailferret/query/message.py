"""``get_message``: one message as headers, a bounded text body and attachment metadata (A§3).

EXAMINE, a UIDVALIDITY check, one FETCH of the summary items and the header block (`L-05`), then
one partial FETCH of the chosen text part (`L-02`). Only when BODYSTRUCTURE is unusable is the
whole message fetched (`L-01`), and only if its declared size allows. Every fetch is ``BODY.PEEK``
on an EXAMINEd folder, so ``\\Seen`` is never set. Attachments are listed, never fetched (D7).

A literal over its cap, or a response over its totals, is hostile: the session raises its typed
breach and this module lets it pass (T-08). All text in the result is mail-derived (untrusted).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final

from mailferret.aliases import AliasRules
from mailferret.content.headers import decode_header_value
from mailferret.content.mime import (
    AttachmentListing,
    MimeTree,
    PartInfo,
    list_attachments,
    parse_bodystructure,
    part_bytes,
    select_body,
    walk_message,
)
from mailferret.imap import LiteralItem, ReadOnlySession
from mailferret.limits import Limits
from mailferret.query.errors import Note, QueryError
from mailferret.query.fetch import batch_size, fetch_batched
from mailferret.query.folders import OpenFolder, open_folder, resolve_folder
from mailferret.query.guarded import guarded_resolve_alias
from mailferret.query.message_text import (
    Notes,
    header_addresses,
    header_text,
    render_part,
)
from mailferret.query.postfilter import parse_header_block
from mailferret.query.windows import MAX_UID

SUMMARY_ITEMS: Final = [
    "RFC822.SIZE",
    "FLAGS",
    "INTERNALDATE",
    "BODYSTRUCTURE",
    "BODY.PEEK[HEADER]",
]
_NO_STRUCTURE: Final = ["RFC822.SIZE", "FLAGS", "INTERNALDATE", "BODY.PEEK[HEADER]"]
_HEADER_KEY: Final = b"BODY[HEADER]"
_FULL_KEY: Final = b"BODY[]"


@dataclass(frozen=True, slots=True)
class MessageHeaders:
    """The headers worth showing, decoded and bounded; every string is mail-derived."""

    subject: str | None = None
    sender: tuple[str, ...] = ()
    to: tuple[str, ...] = ()
    cc: tuple[str, ...] = ()
    reply_to: tuple[str, ...] = ()
    date: str | None = None
    message_id: str | None = None


@dataclass(frozen=True, slots=True)
class AttachmentMeta:
    """Metadata of one attachment from BODYSTRUCTURE; ``size`` is the declared, encoded size."""

    section: str
    content_type: str
    size: int | None
    filename: str | None
    disposition: str | None
    content_id: str | None


@dataclass(frozen=True, slots=True)
class MessageResult:
    """``body`` is ``None`` when the message has no text part or none could be read.

    ``truncated`` covers the body only. ``alias`` is the resolved recipient alias address.
    """

    folder: OpenFolder
    uid: int
    flags: tuple[str, ...]
    internal_date: datetime | None
    size: int | None
    headers: MessageHeaders
    body: str | None
    body_type: str | None
    truncated: bool
    attachments: tuple[AttachmentMeta, ...]
    attachments_total: int
    alias: str | None
    notes: tuple[Note, ...]


@dataclass(frozen=True, slots=True)
class _Summary:
    fields: dict[bytes, Any]
    header: bytes
    structure: object | None


@dataclass(slots=True)
class _Body:
    text: str | None = None
    content_type: str | None = None
    truncated: bool = False
    listing: AttachmentListing | None = None


def get_message(
    session: ReadOnlySession,
    folder: str,
    uid: int,
    uidvalidity: int,
    rules: AliasRules | None = None,
    limits: Limits | None = None,
    *,
    max_chars: int | None = None,
) -> MessageResult:
    """The message ``uid`` of ``folder``, if the folder's UIDVALIDITY is still ``uidvalidity``.

    ``max_chars`` is clamped to `L-03`. A missing message is ``not_found``; a changed UIDVALIDITY
    is ``invalid_input``, as for a paging cursor.
    """
    limits = limits or Limits()
    if type(uid) is not int or not 1 <= uid <= MAX_UID:
        raise QueryError("invalid_input", detail="uid")
    if type(uidvalidity) is not int or not 1 <= uidvalidity <= MAX_UID:
        raise QueryError("invalid_input", detail="uidvalidity")
    if max_chars is not None and (type(max_chars) is not int or max_chars < 1):
        raise QueryError("invalid_input", detail="max_chars")
    cap = limits.max_body_chars if max_chars is None else min(max_chars, limits.max_body_chars)
    info = open_folder(session, resolve_folder(session, folder, limits), limits)
    if info.uidvalidity != uidvalidity:
        raise QueryError("invalid_input", detail="message_ref no longer matches the mailbox")
    notes = Notes()
    summary = _summary(session, uid, limits)
    size = summary.fields.get(b"RFC822.SIZE")
    size = size if type(size) is int and size >= 0 else None
    block = parse_header_block(summary.header)
    headers = MessageHeaders(
        header_text(block.get("subject"), limits, notes),
        header_addresses(block.get("from"), limits, notes),
        header_addresses(block.get("to"), limits, notes),
        header_addresses(block.get("cc"), limits, notes),
        header_addresses(block.get("reply-to"), limits, notes),
        header_text(block.get("date"), limits, notes),
        header_text(block.get("message-id"), limits, notes),
    )
    tree = parse_bodystructure(summary.structure, limits)
    if tree.usable:
        body = _from_structure(session, uid, tree, cap, limits, notes)
    else:
        notes.add(Note("unusable_structure"))
        body = _from_whole(session, uid, size, cap, limits, notes)
    resolution = guarded_resolve_alias(block, rules, limits) if rules is not None else None
    if rules is not None and resolution is None:
        notes.add(Note("malformed"))
    if resolution is not None and resolution.truncated:
        notes.add(Note("headers_truncated"))
    listing = body.listing
    return MessageResult(
        info,
        uid,
        _flags(summary.fields.get(b"FLAGS"), limits, notes),
        _date(summary.fields.get(b"INTERNALDATE")),
        size,
        headers,
        body.text,
        body.content_type,
        body.truncated,
        tuple(_meta(p) for p in listing.items) if listing else (),
        listing.total if listing else 0,
        resolution.alias.address if resolution is not None and resolution.alias else None,
        tuple(notes.items),
    )


def _summary(session: ReadOnlySession, uid: int, limits: Limits) -> _Summary:
    """The summary FETCH; a response imapclient cannot parse is asked again without a structure."""
    got = fetch_batched(session, [uid], SUMMARY_ITEMS, LiteralItem.HEADER, limits)
    if got.skipped:
        raise QueryError("limit_exceeded", "L-26")
    structured = uid not in got.failed
    if not structured:
        got = fetch_batched(session, [uid], _NO_STRUCTURE, LiteralItem.HEADER, limits)
        if got.skipped:
            raise QueryError("limit_exceeded", "L-26")
        if uid in got.failed:
            raise QueryError("server_error")
    fields = got.data.get(uid)
    if fields is None:
        raise QueryError("not_found")
    header = _literal(fields, _HEADER_KEY)
    if header is None:
        raise QueryError("server_error")
    return _Summary(fields, header, fields.get(b"BODYSTRUCTURE") if structured else None)


def _literal(fields: dict[bytes, Any], key: bytes) -> bytes | None:
    for name, value in fields.items():
        if isinstance(name, bytes) and name.upper() == key and isinstance(value, bytes):
            return value
    return None


def _from_structure(
    session: ReadOnlySession, uid: int, tree: MimeTree, cap: int, limits: Limits, notes: Notes
) -> _Body:
    selection = select_body(tree, limits)
    notes.content((*tree.notes, *selection.notes))
    listing = list_attachments(tree, selection.part, limits)
    notes.content(listing.notes)
    body = _Body(listing=listing)
    part = selection.part
    if part is None:
        return body
    end = limits.max_part_bytes
    if batch_size(limits, LiteralItem.PART) == 0:
        notes.add(Note("limit_exceeded", "L-26"))
        return body
    key = f"BODY[{part.section}]"
    got = fetch_batched(
        session, [uid], [f"BODY.PEEK[{part.section}]<0.{end}>"], LiteralItem.PART, limits
    )
    data = _literal(got.data.get(uid, {}), f"{key}<0>".encode())
    partial = data is not None and len(data) >= end
    if data is None and uid in got.failed and part.size is not None and part.size <= end:
        # A server that answers a range in a form imapclient cannot read: the part is small
        # enough to ask for whole, and the literal cap still holds on read.
        got = fetch_batched(
            session, [uid], [f"BODY.PEEK[{part.section}]"], LiteralItem.PART, limits
        )
        data = _literal(got.data.get(uid, {}), key.encode())
    if data is None:
        notes.add(Note("unreadable", part=part.section))
        return body
    return _decoded(body, part, data, partial, cap, limits, notes)


def _from_whole(
    session: ReadOnlySession,
    uid: int,
    size: int | None,
    cap: int,
    limits: Limits,
    notes: Notes,
) -> _Body:
    """The structure could not be read: parse the raw message, if it is allowed to be fetched."""
    body = _Body()
    if size is None or size > limits.max_message_bytes:
        notes.add(Note("limit_exceeded", LiteralItem.MESSAGE.limit_id))
        return body
    if batch_size(limits, LiteralItem.MESSAGE) == 0:
        notes.add(Note("limit_exceeded", "L-26"))
        return body
    got = fetch_batched(session, [uid], ["BODY.PEEK[]"], LiteralItem.MESSAGE, limits)
    raw = _literal(got.data.get(uid, {}), _FULL_KEY)
    if raw is None:
        notes.add(Note("unreadable"))
        return body
    tree = walk_message(raw, limits)
    if not tree.usable:
        notes.content(tree.notes)
        return body
    selection = select_body(tree, limits)
    notes.content((*tree.notes, *selection.notes))
    body.listing = list_attachments(tree, selection.part, limits)
    notes.content(body.listing.notes)
    if selection.part is None:
        return body
    data = part_bytes(raw, selection.part, limits)
    return _decoded(body, selection.part, data, False, cap, limits, notes)


def _decoded(
    body: _Body, part: PartInfo, data: bytes, partial: bool, cap: int, limits: Limits, notes: Notes
) -> _Body:
    try:
        rendered = render_part(
            part, data, partial=partial, max_chars=cap, limits=limits, notes=notes
        )
    except Exception:  # per-part fault isolation: hostile bytes can fail any codec
        notes.add(Note("part_failed", part=part.section))
        return body
    if rendered.text is None:
        return body
    body.text, body.content_type, body.truncated = (
        rendered.text,
        part.content_type,
        rendered.truncated,
    )
    return body


def _flags(raw: object, limits: Limits, notes: Notes) -> tuple[str, ...]:
    if not isinstance(raw, tuple | list):
        return ()
    decoded = [decode_header_value(f, limits) for f in raw if isinstance(f, bytes | str)]
    for flag in decoded:
        if flag.truncated:
            notes.add(Note("limit_exceeded", "L-04"))
        if flag.stripped:
            notes.add(Note("format_stripped"))
    return tuple(flag.text for flag in decoded)


def _date(raw: object) -> datetime | None:
    return raw if isinstance(raw, datetime) else None


def _meta(part: PartInfo) -> AttachmentMeta:
    return AttachmentMeta(
        part.section,
        part.content_type,
        part.size,
        part.filename,
        part.disposition,
        part.content_id,
    )
