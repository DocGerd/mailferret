"""Bounded MIME structure: BODYSTRUCTURE and raw walks, part selection, part decoding (T-05).

Everything here treats its input as hostile: walks are iterative (no recursion), count every
node against ``L-07`` and depth against ``L-06``, never allocate from a declared size, and parse
each part in its own try block so one bad part costs a note, not the message. Notes carry codes,
limit IDs and part sections only, never mail-derived text.
"""

from __future__ import annotations

import base64
import binascii
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from itertools import islice
from typing import Final, Literal

from mailferret.content.charset import decode_text
from mailferret.content.headers import (
    Parameters,
    decode_header_value,
    decode_parameters,
    parse_header_parameters,
)
from mailferret.content.truncate import truncate_chars
from mailferret.limits import (
    MAX_PARAMETER_PAIRS,
    MIME_BOUNDARY_CHARS,
    MIME_ENCODING_CHARS,
    MIME_TOKEN_CHARS,
    SCAN_FACTOR,
    Limits,
)

_DEFAULT_LIMITS: Final = Limits()
_TOKEN: Final = re.compile(rf"[a-z0-9!#$&^_.+-]{{1,{MIME_TOKEN_CHARS}}}")
_TYPE: Final = re.compile(
    rf"[a-z0-9!#$&^_.+-]{{1,{MIME_TOKEN_CHARS}}}/[a-z0-9!#$&^_.+-]{{1,{MIME_TOKEN_CHARS}}}"
)
_PADDING: Final = re.compile(rb"=+")
_HEADERS: Final = frozenset(
    {b"content-type", b"content-transfer-encoding", b"content-disposition", b"content-id"}
)
_BASE64_JUNK: Final = bytes(
    b
    for b in range(256)
    if b not in b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/="
)
_HEX: Final = b"0123456789abcdefABCDEF"
_IDENTITY_ENCODINGS: Final = frozenset({"7bit", "8bit", "binary", ""})
_BODY_TYPES: Final = ("text/plain", "text/html")
_MESSAGE: Final = "message/rfc822"
_EXPIRY_EVERY: Final = 16

NoteKind = Literal[
    "limit_exceeded",
    "malformed",
    "part_failed",
    "charset_fallback",
    "unsupported",
    "extra_text",
    "format_stripped",
    "memory_cap_unavailable",
    "hidden_content_removed",
    "html_structure_removed",
    "html_comments_removed",
    "html_nesting_limit",
]


@dataclass(frozen=True, slots=True)
class Note:
    """A fact about the input; ``limit`` is an L-table ID, ``part`` an IMAP section."""

    kind: NoteKind
    limit: str | None = None
    part: str | None = None


@dataclass(frozen=True, slots=True)
class PartInfo:
    """A leaf part. ``size`` is a declared hint (BODYSTRUCTURE) or the encoded body length."""

    section: str
    content_type: str
    encoding: str
    size: int | None
    depth: int
    charset: str | None = None
    disposition: str | None = None
    filename: str | None = None
    content_id: str | None = None
    span: tuple[int, int] | None = None
    alternative: str | None = None
    stripped: bool = False
    """Characters were removed from ``filename`` or ``content_id``."""
    nested: bool = False
    """Inside an encapsulated ``message/rfc822``: always an attachment, never the body."""

    @property
    def is_attachment(self) -> bool:
        if self.nested or self.disposition == "attachment" or self.filename:
            return True
        return self.content_type not in _BODY_TYPES


@dataclass(frozen=True, slots=True)
class MimeTree:
    """Leaf parts in document order. ``usable`` is false only if no structure could be read."""

    parts: tuple[PartInfo, ...]
    notes: tuple[Note, ...]
    usable: bool


@dataclass(frozen=True, slots=True)
class BodySelection:
    """The chosen body, plus inline text parts that are neither it nor one of its alternatives."""

    part: PartInfo | None
    fetch_bytes: int
    notes: tuple[Note, ...] = ()
    extra: tuple[PartInfo, ...] = ()


@dataclass(frozen=True, slots=True)
class AttachmentListing:
    items: tuple[PartInfo, ...]
    total: int
    truncated: bool
    notes: tuple[Note, ...] = ()


@dataclass(frozen=True, slots=True)
class DecodedPart:
    section: str
    text: str | None
    charset: str | None
    truncated: bool
    notes: tuple[Note, ...] = ()


class _Notes:
    def __init__(self) -> None:
        self._seen: set[tuple[NoteKind, str | None, str | None]] = set()
        self.items: list[Note] = []

    def add(self, kind: NoteKind, limit: str | None = None, part: str | None = None) -> None:
        key = (kind, limit, None if limit else part)
        if key not in self._seen:
            self._seen.add(key)
            self.items.append(Note(kind, limit, part))


def _join(section: str, index: int) -> str:
    return f"{section}.{index}" if section else str(index)


def _token(value: object, default: str) -> str:
    if isinstance(value, bytes | str) and len(value) > MIME_TOKEN_CHARS:
        return default
    if isinstance(value, bytes):
        value = value.decode("latin-1")
    if isinstance(value, str):
        lowered = value.strip().lower()
        if _TOKEN.fullmatch(lowered):
            return lowered
    return default


def _encoding(value: object) -> str:
    """Cut to L-56 before any copy; an over-long value stays unstripped."""
    if not isinstance(value, bytes | str):
        return ""
    over = len(value) > MIME_ENCODING_CHARS
    text = value[:MIME_ENCODING_CHARS]
    text = text.decode("latin-1") if isinstance(text, bytes) else text
    return (text.lower() if over else text.strip().lower())[:MIME_ENCODING_CHARS]


def _size(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def _content_id(value: object, limits: Limits) -> tuple[str | None, bool]:
    if isinstance(value, bytes | str):
        decoded = decode_header_value(value, limits)
        return decoded.text, decoded.stripped
    return None, False


def _filename(disposition: Parameters, content_type: Parameters) -> tuple[str | None, bool]:
    """The name from the disposition, else from the type, and whether a name read lost characters.

    A name that is empty once cleaned counts as read; one after the chosen name does not.
    """
    stripped = False
    for source, key in ((disposition, "filename"), (content_type, "name")):
        stripped = stripped or key in source.stripped_names
        name = source.values.get(key)
        if name:
            return name, stripped
    return None, stripped


def _pairs(value: object) -> list[tuple[bytes | str, bytes | str]]:
    if not isinstance(value, tuple | list):
        return []
    flat = list(islice(value, MAX_PARAMETER_PAIRS * 2))
    return [
        (name, val)
        for name, val in zip(flat[0::2], flat[1::2], strict=False)
        if isinstance(name, bytes | str) and isinstance(val, bytes | str)
    ]


def _pairs_dropped(value: object) -> bool:
    return isinstance(value, tuple | list) and len(value) > MAX_PARAMETER_PAIRS * 2


def _param_values(value: object, limits: Limits) -> Parameters:
    return decode_parameters(_pairs(value), limits)


def _disposition(value: object, limits: Limits) -> tuple[str | None, Parameters]:
    if isinstance(value, tuple | list) and len(value) >= 1 and isinstance(value[0], bytes | str):
        name = _token(value[0], "")
        params = _param_values(value[1], limits) if len(value) > 1 else Parameters({}, False)
        return name or None, params
    return None, Parameters({}, False)


# --- BODYSTRUCTURE ----------------------------------------------------------------------------


def _is_multipart(node: tuple[object, ...] | list[object]) -> bool:
    return bool(node) and isinstance(node[0], list | tuple)


def _children(node: tuple[object, ...] | list[object], budget: int) -> tuple[list[object], str]:
    """Children (at most ``budget``) and the multipart subtype (``""`` if not read)."""
    first = node[0]
    if isinstance(first, list):
        return list(islice(first, budget)), _token(node[1], "") if len(node) > 1 else ""
    out: list[object] = []
    for item in islice(node, budget):
        if not isinstance(item, tuple):
            break
        out.append(item)
    subtype = _token(node[len(out)], "") if len(out) < min(budget, len(node)) else ""
    return out, subtype


def _leaf(
    node: tuple[object, ...] | list[object],
    section: str,
    depth: int,
    limits: Limits,
    alternative: str | None = None,
    notes: _Notes | None = None,
    nested: bool = False,
) -> PartInfo:
    if len(node) < 7:
        raise ValueError("short body part")
    maintype = _token(node[0], "application")
    subtype = _token(node[1], "octet-stream")
    content_type = f"{maintype}/{subtype}"
    params = _param_values(node[2], limits)
    index = 9 if maintype == "text" else 11 if content_type == _MESSAGE else 8
    dispo = node[index] if len(node) > index else None
    disposition, disp_params = _disposition(dispo, limits)
    if notes is not None and (
        _pairs_dropped(node[2])
        or (isinstance(dispo, tuple | list) and len(dispo) > 1 and _pairs_dropped(dispo[1]))
    ):
        notes.add("limit_exceeded", "L-68")
    filename, name_stripped = _filename(disp_params, params)
    content_id, id_stripped = _content_id(node[3], limits)
    return PartInfo(
        section=section,
        content_type=content_type,
        encoding=_encoding(node[5]),
        size=_size(node[6]),
        depth=depth,
        charset=params.values.get("charset"),
        disposition=disposition,
        filename=filename,
        content_id=content_id,
        alternative=alternative,
        stripped=name_stripped or id_stripped,
        nested=nested,
    )


def parse_bodystructure(structure: object, limits: Limits = _DEFAULT_LIMITS) -> MimeTree:
    """Flatten an imapclient ``BODYSTRUCTURE`` value (or any tuple/list of that shape).

    The walk stops at ``max_mime_depth`` (L-06) and ``max_mime_parts`` (L-07) with a note and a
    still-usable tree. A node that cannot be read is dropped with a ``part_failed`` note. A
    ``message/rfc822`` part is listed and, under an identity transfer encoding, its body is walked
    too, numbered as in RFC 3501 (``N.1``, ``N.2``, ...); its parts are ``nested``.
    """
    notes = _Notes()
    parts: list[PartInfo] = []
    if not isinstance(structure, tuple | list) or not structure:
        return MimeTree((), (Note("malformed"),), False)
    # node, depth, section, alternative group, nested, is the body of a message at ``section``
    stack: list[tuple[object, int, str, str | None, bool, bool]] = [
        (structure, 1, "", None, False, True)
    ]
    visited = 0
    failed = False
    while stack:
        node, depth, section, alternative, nested, root = stack.pop()
        if visited >= limits.max_mime_parts:
            notes.add("limit_exceeded", "L-07")
            break
        visited += 1
        if depth > limits.max_mime_depth:
            notes.add("limit_exceeded", "L-06")
            continue
        leaf_section = _join(section, 1) if root else section
        try:
            if not isinstance(node, tuple | list) or not node:
                raise ValueError("not a body part")
            if _is_multipart(node):
                kids, subtype = _children(node, limits.max_mime_parts - visited + 1)
                if not kids:
                    notes.add("malformed", part=section or "1")
                    failed = True
                group = alternative or ((section or "0") if subtype == "alternative" else None)
                for index in reversed(range(len(kids))):
                    stack.append(
                        (kids[index], depth + 1, _join(section, index + 1), group, nested, False)
                    )
            else:
                part = _leaf(node, leaf_section, depth, limits, alternative, notes, nested)
                parts.append(part)
                identity = isinstance(node[5], bytes | str) and part.encoding in _IDENTITY_ENCODINGS
                if part.content_type == _MESSAGE and identity:
                    body = node[8] if len(node) > 8 else None
                    if isinstance(body, tuple | list) and body:
                        stack.append((body, depth + 1, leaf_section, None, True, True))
                    else:
                        notes.add("malformed", part=leaf_section)
        except Exception:  # per-part fault isolation: hostile shapes raise anything
            notes.add("part_failed", part=leaf_section)
            failed = True
    usable = bool(parts) or not failed
    return MimeTree(tuple(parts), tuple(notes.items), usable)


# --- raw message ------------------------------------------------------------------------------


def _header_block(raw: bytes, start: int, end: int) -> tuple[int, int]:
    """Return ``(header_end, body_start)`` of the part spanning ``raw[start:end]``."""
    if raw.startswith(b"\r\n", start, end):
        return start, start + 2
    if raw.startswith(b"\n", start, end):
        return start, start + 1
    lf = raw.find(b"\n\n", start, end)
    crlf = raw.find(b"\n\r\n", start, end)
    candidates = [(i + 1, i + 2) for i in (lf,) if i >= 0]
    candidates += [(i + 1, i + 3) for i in (crlf,) if i >= 0]
    if not candidates:
        return end, end
    return min(candidates)


def _read_headers(
    raw: bytes, start: int, header_end: int, limits: Limits, notes: _Notes
) -> dict[bytes, bytes]:
    cap = start + limits.max_header_bytes
    if header_end > cap:
        notes.add("limit_exceeded", "L-05")
    out: dict[bytes, bytes] = {}
    name: bytes | None = None
    value: list[bytes] = []

    def flush() -> None:
        if name is not None and name in _HEADERS and name not in out:
            out[name] = b" ".join(value)

    for line in raw[start : min(header_end, cap)].split(b"\n"):
        line = line.rstrip(b"\r")
        if line[:1] in (b" ", b"\t"):
            if name is not None:
                value.append(line.strip())
            continue
        flush()
        key, sep, rest = line.partition(b":")
        name = key.strip().lower() if sep else None
        value = [rest.strip()]
    flush()
    return out


def _split_multipart(
    raw: bytes,
    body_start: int,
    end: int,
    boundary: bytes,
    limit: int,
    expired: Callable[[], bool] | None = None,
) -> tuple[list[tuple[int, int]], bool, bool]:
    """Child spans (at most ``limit`` + 1), whether the closing delimiter was seen, and whether
    ``expired`` stopped the scan (the spans are then incomplete).

    The line-anchored delimiter match runs in the ``re`` engine, not in a Python loop.
    """
    pattern = re.compile(rb"^--" + re.escape(boundary) + rb"(--)?[ \t]*(?:\r?\n|\Z)", re.MULTILINE)
    spans: list[tuple[int, int]] = []
    child: int | None = None
    for count, match in enumerate(pattern.finditer(raw, body_start, end), 1):
        if expired is not None and count % _EXPIRY_EVERY == 0 and expired():
            return spans, False, True
        if child is not None:
            stop = match.start()
            if stop > child and raw[stop - 1] == 10:
                stop -= 1
                if stop > child and raw[stop - 1] == 13:
                    stop -= 1
            spans.append((child, stop))
        if match.group(1) is not None:
            return spans, True, False
        child = match.end()
        if len(spans) > limit:
            return spans, False, False
    if child is not None:
        spans.append((child, end))
    return spans, False, False


def _raw_leaf(
    raw: bytes,
    headers: Mapping[bytes, bytes],
    content_type: str,
    section: str,
    depth: int,
    body: tuple[int, int],
    limits: Limits,
    alternative: str | None = None,
    nested: bool = False,
) -> PartInfo:
    ctype = parse_header_parameters(headers.get(b"content-type", b""), limits)
    dispo = parse_header_parameters(headers.get(b"content-disposition", b""), limits)
    cid = headers.get(b"content-id")
    filename, name_stripped = _filename(dispo.parameters, ctype.parameters)
    content_id, id_stripped = _content_id(cid, limits)
    return PartInfo(
        section=section,
        content_type=content_type,
        encoding=_encoding(headers.get(b"content-transfer-encoding", b"")),
        size=body[1] - body[0],
        depth=depth,
        charset=ctype.parameters.values.get("charset"),
        disposition=_token(dispo.value, "") or None,
        filename=filename,
        content_id=content_id,
        span=body,
        alternative=alternative,
        stripped=name_stripped or id_stripped,
        nested=nested,
    )


def _opaque(
    raw: bytes,
    headers: Mapping[bytes, bytes],
    section: str,
    depth: int,
    body: tuple[int, int],
    limits: Limits,
    alternative: str | None,
    nested: bool,
) -> PartInfo:
    """A part whose structure cannot be trusted: listed, never read as text."""
    return _raw_leaf(
        raw, headers, "application/octet-stream", section, depth, body, limits, alternative, nested
    )


def walk_message(
    raw: bytes,
    limits: Limits = _DEFAULT_LIMITS,
    *,
    expired: Callable[[], bool] | None = None,
) -> MimeTree:
    """Walk a full RFC 822 message (the ``BODY.PEEK[]`` fallback) without copying regions.

    Only the first ``max_message_bytes`` (L-01) are read. A part is a leaf unless it is a
    multipart with a usable boundary. A ``message/rfc822`` part is listed and, under an identity
    transfer encoding, its body is walked like a message, with the sections and ``nested`` flags
    :func:`parse_bodystructure` gives. Once ``expired`` (the caller's L-13 deadline) says so, the
    walk stops with a note; the tree is then usable only if it has parts.
    """
    notes = _Notes()
    end = len(raw)
    if end > limits.max_message_bytes:
        end = limits.max_message_bytes
        notes.add("limit_exceeded", "L-01")
    parts: list[PartInfo] = []
    failed = False
    stopped = False
    # start, stop, depth, section, default type, alternative group, nested, is a message body
    stack: list[tuple[int, int, int, str, str, str | None, bool, bool]] = [
        (0, end, 1, "", "text/plain", None, False, True)
    ]
    scan_left = SCAN_FACTOR * limits.max_message_bytes
    visited = 0

    while stack:
        start, stop, depth, section, default, alternative, nested, root = stack.pop()
        if expired is not None and expired():
            stopped = True
            break
        if visited >= limits.max_mime_parts:
            notes.add("limit_exceeded", "L-07")
            break
        visited += 1
        if depth > limits.max_mime_depth:
            notes.add("limit_exceeded", "L-06")
            continue
        leaf_section = _join(section, 1) if root else section
        try:
            header_end, body_start = _header_block(raw, start, stop)
            headers = _read_headers(raw, start, header_end, limits, notes)
            body = (body_start, stop)
            if header_end - start > limits.max_header_bytes:
                parts.append(
                    _opaque(raw, headers, leaf_section, depth, body, limits, alternative, nested)
                )
                continue
            ctype = parse_header_parameters(headers.get(b"content-type", b""), limits)
            content_type = ctype.value if _TYPE.fullmatch(ctype.value) else default
            if content_type.startswith("multipart/"):
                if ctype.parameters.truncated:
                    notes.add("limit_exceeded", "L-05")
                    parts.append(
                        _opaque(
                            raw, headers, leaf_section, depth, body, limits, alternative, nested
                        )
                    )
                    continue
                boundary = ctype.parameters.values.get("boundary", "").encode("utf-8", "replace")
                kids: list[tuple[int, int]] = []
                if 0 < len(boundary) <= MIME_BOUNDARY_CHARS:
                    cost = stop - body_start
                    if cost > scan_left:
                        notes.add("limit_exceeded", "L-01")
                        parts.append(
                            _opaque(
                                raw, headers, leaf_section, depth, body, limits, alternative, nested
                            )
                        )
                        continue
                    scan_left -= cost
                    room = limits.max_mime_parts - visited + 1
                    kids, closed, stopped = _split_multipart(
                        raw, body_start, stop, boundary, room, expired
                    )
                    if stopped:
                        break
                    if kids and not closed and len(kids) <= room:
                        notes.add("malformed", part=section or "1")
                if kids:
                    child_default = _MESSAGE if content_type == "multipart/digest" else "text/plain"
                    group = alternative or (
                        (section or "0") if content_type == "multipart/alternative" else None
                    )
                    for index in reversed(range(len(kids))):
                        child = kids[index]
                        stack.append(
                            (
                                child[0],
                                child[1],
                                depth + 1,
                                _join(section, index + 1),
                                child_default,
                                group,
                                nested,
                                False,
                            )
                        )
                    continue
                notes.add("malformed", part=section or "1")
                content_type = "text/plain"
            part = _raw_leaf(
                raw, headers, content_type, leaf_section, depth, body, limits, alternative, nested
            )
            parts.append(part)
            if content_type == _MESSAGE and part.encoding in _IDENTITY_ENCODINGS:
                if body_start < stop:
                    stack.append(
                        (body_start, stop, depth + 1, leaf_section, "text/plain", None, True, True)
                    )
                else:
                    notes.add("malformed", part=leaf_section)
        except Exception:  # per-part fault isolation
            notes.add("part_failed", part=leaf_section)
            failed = True
    if stopped:
        notes.add("limit_exceeded", "L-13")
    usable = bool(parts) or not (failed or stopped)
    return MimeTree(tuple(parts), tuple(notes.items), usable)


# --- selection ------------------------------------------------------------------------------


def select_body(tree: MimeTree, limits: Limits = _DEFAULT_LIMITS) -> BodySelection:
    """Pick the body: the first inline text part in document order.

    Only inside a ``multipart/alternative`` does ``text/plain`` win over ``text/html``; the
    renditions share ``PartInfo.alternative``, the outermost alternative above them. Other inline
    text parts are returned in ``extra`` (one rendition per other alternative group, plain first),
    each with an ``extra_text`` note, so the caller can fetch them instead of losing them.

    ``fetch_bytes`` is the partial-fetch length, always ``max_part_bytes`` (L-02): a declared
    size is a hint and never shortens the fetch. A declared size over the cap adds an L-02 note;
    the cap is enforced on read.
    """
    inline = [p for p in tree.parts if p.content_type in _BODY_TYPES and not p.is_attachment]
    if not inline:
        return BodySelection(None, 0)
    chosen = inline[0]
    group = chosen.alternative
    if group is not None:
        siblings = [p for p in inline if p.alternative == group]
        chosen = next((p for p in siblings if p.content_type == "text/plain"), chosen)
    extra: list[PartInfo] = []
    seen: dict[str, int] = {}
    for part in inline:
        if part is chosen or (group is not None and part.alternative == group):
            continue
        if part.alternative is None:
            extra.append(part)
        elif part.alternative not in seen:
            seen[part.alternative] = len(extra)
            extra.append(part)
        elif part.content_type == "text/plain":
            extra[seen[part.alternative]] = part
    notes = [Note("extra_text", None, p.section) for p in extra]
    cap = limits.max_part_bytes
    if chosen.size is not None and chosen.size > cap:
        notes.append(Note("limit_exceeded", "L-02", chosen.section))
    return BodySelection(chosen, cap, tuple(notes), tuple(extra))


def list_attachments(
    tree: MimeTree, body: PartInfo | None = None, limits: Limits = _DEFAULT_LIMITS
) -> AttachmentListing:
    """Attachments in order, at most ``max_attachments_listed`` (L-18); ``total`` counts all."""
    found = [p for p in tree.parts if p.is_attachment and p is not body]
    kept = tuple(found[: limits.max_attachments_listed])
    cut = len(found) > len(kept)
    return AttachmentListing(
        kept, len(found), cut, (Note("limit_exceeded", "L-18"),) if cut else ()
    )


def attachment_fetchable(part: PartInfo, limits: Limits = _DEFAULT_LIMITS) -> bool:
    """False if the declared size already exceeds ``max_attachment_bytes`` (L-08)."""
    return part.size is None or part.size <= limits.max_attachment_bytes


# --- decoding -------------------------------------------------------------------------------


def _decode_base64(data: bytes, *, partial: bool) -> bytes:
    clean = data.translate(None, _BASE64_JUNK)
    out = bytearray()
    pos = 0
    for run in _PADDING.finditer(clean):
        out += _decode_base64_unit(clean[pos : run.start()], final=True)
        pos = run.end()
    out += _decode_base64_unit(clean[pos:], final=not partial)
    return bytes(out)


def _decode_base64_unit(unit: bytes, *, final: bool) -> bytes:
    tail = len(unit) % 4
    if tail:
        unit = unit[:-tail] if tail == 1 or not final else unit + b"=" * (4 - tail)
    try:
        return base64.b64decode(unit, validate=True)
    except (binascii.Error, ValueError):
        return b""


def _decode_qp(data: bytes, *, partial: bool) -> bytes:
    if partial:
        cut = data.rfind(b"=", max(0, len(data) - 2))
        if cut >= 0 and all(c in _HEX for c in data[cut + 1 :]):
            data = data[:cut]
    return binascii.a2b_qp(data)


def decode_transfer(data: bytes, encoding: str, *, partial: bool = False) -> bytes | None:
    """Undo the transfer encoding; ``None`` if ``encoding`` is not one this module decodes."""
    if encoding == "base64":
        return _decode_base64(data, partial=partial)
    if encoding == "quoted-printable":
        return _decode_qp(data, partial=partial)
    if encoding in _IDENTITY_ENCODINGS:
        return data
    return None


def decode_part(
    part: PartInfo,
    data: bytes,
    *,
    partial: bool = False,
    max_chars: int | None = None,
    limits: Limits = _DEFAULT_LIMITS,
) -> DecodedPart:
    """Transfer-decode, charset-decode and cap one part's bytes.

    ``data`` is the part body as fetched. ``partial`` says a partial fetch cut it, which marks the
    result truncated with an L-02 note. Input over ``max_part_bytes`` (L-02) is cut the same way.
    Output is capped at ``min(max_chars, max_body_chars)`` (L-03), except ``text/html``: its markup
    is converted first (A§3 step 7), so the caller truncates after that.
    """
    notes = _Notes()
    cut = len(data) > limits.max_part_bytes
    if cut:
        data = data[: limits.max_part_bytes]
    incomplete = partial or cut
    if incomplete:
        notes.add("limit_exceeded", "L-02", part.section)
    raw = decode_transfer(data, part.encoding, partial=incomplete)
    if raw is None:
        notes.add("unsupported", part=part.section)
        raw = data
    decoded = decode_text(raw, part.charset, partial=incomplete, limits=limits)
    if decoded.fallback:
        notes.add("charset_fallback", part=part.section)
    if decoded.truncated:
        notes.add("limit_exceeded", "L-02", part.section)
    text = decoded.text
    text_cut = False
    if part.content_type != "text/html":
        cap = limits.max_body_chars if max_chars is None else min(max_chars, limits.max_body_chars)
        capped = truncate_chars(text, cap)
        text, text_cut = capped.text, capped.truncated
        if text_cut:
            notes.add("limit_exceeded", "L-03", part.section)
    return DecodedPart(
        part.section,
        text,
        decoded.charset,
        incomplete or decoded.truncated or text_cut,
        tuple(notes.items),
    )


def part_bytes(raw: bytes, part: PartInfo, limits: Limits = _DEFAULT_LIMITS) -> bytes:
    """The encoded body of a part from :func:`walk_message`, at most ``max_part_bytes`` + 1 bytes
    (L-02): a result longer than ``max_part_bytes`` says the part was cut."""
    if part.span is None:
        raise ValueError("part has no span")
    start, stop = part.span
    return raw[start : min(stop, start + limits.max_part_bytes + 1)]
