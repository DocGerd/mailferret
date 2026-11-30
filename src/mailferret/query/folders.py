"""Folders: listing with counts, validation of a name against LIST, and EXAMINE (T-09, T-14)."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Final

from mailferret.imap import CommandRejected, ReadOnlySession
from mailferret.limits import Limits
from mailferret.query.deadline import Deadline
from mailferret.query.errors import QueryError
from mailferret.query.windows import MAX_UID

_CONTROL: Final = re.compile(r"[\x00-\x1f\x7f]")
_SPECIAL_USE: Final = frozenset(
    {"\\all", "\\archive", "\\drafts", "\\flagged", "\\junk", "\\sent", "\\trash", "\\important"}
)
_UNSELECTABLE: Final = frozenset({"\\noselect", "\\nonexistent"})


@dataclass(frozen=True, slots=True)
class Folder:
    """``name`` is mail-derived (untrusted); counts are ``None`` when not asked or unreadable."""

    name: str
    delimiter: str | None
    selectable: bool
    special_use: str | None
    total: int | None = None
    unseen: int | None = None


@dataclass(frozen=True, slots=True)
class FolderList:
    folders: tuple[Folder, ...]
    truncated: bool


@dataclass(frozen=True, slots=True)
class OpenFolder:
    """The EXAMINE result the paging and the message references are bound to."""

    name: str
    uidvalidity: int
    uidnext: int
    exists: int


def _flag(raw: object) -> str:
    return (raw.decode("ascii", "replace") if isinstance(raw, bytes) else str(raw)).lower()


def _entries(listing: Iterable[Any]) -> list[tuple[frozenset[str], str | None, str]]:
    out: list[tuple[frozenset[str], str | None, str]] = []
    for entry in listing:
        try:
            flags, delimiter, name = entry
        except (TypeError, ValueError):
            continue
        if not isinstance(name, str):
            continue
        sep = delimiter.decode("ascii", "replace") if isinstance(delimiter, bytes) else delimiter
        out.append((frozenset(_flag(f) for f in flags), sep, name))
    return out


def _count(value: object) -> int | None:
    return value if type(value) is int and 0 <= value <= MAX_UID else None


def list_folders(
    session: ReadOnlySession,
    limits: Limits | None = None,
    *,
    counts: bool = True,
    deadline: Deadline | None = None,
) -> FolderList:
    """At most `L-21` folders; ``truncated`` if more exist or the counts were cut short.

    A name with a control character is listed but never sent back to the server.
    """
    limits = limits or Limits()
    entries = _entries(session.list_folders())
    truncated = len(entries) > limits.max_folders
    folders: list[Folder] = []
    for flags, delimiter, name in entries[: limits.max_folders]:
        selectable = not flags & _UNSELECTABLE
        use = next(iter(sorted(flags & _SPECIAL_USE)), None)
        total = unseen = None
        if counts and selectable and not _CONTROL.search(name):
            if deadline is not None and deadline.near():
                truncated = True
            else:
                total, unseen = _status(session, name)
        folders.append(Folder(name, delimiter, selectable, use, total, unseen))
    return FolderList(tuple(folders), truncated)


def _status(session: ReadOnlySession, name: str) -> tuple[int | None, int | None]:
    try:
        data = session.folder_status(name, ["MESSAGES", "UNSEEN"])
    except CommandRejected:
        return None, None
    if not isinstance(data, dict):
        return None, None
    return _count(data.get(b"MESSAGES")), _count(data.get(b"UNSEEN"))


def resolve_folder(session: ReadOnlySession, name: str, limits: Limits | None = None) -> str:
    """``name`` as LIST knows it, or ``QueryError("not_found")``; nothing else reaches EXAMINE.

    Exact match over every LIST entry (`L-21` caps what ``list_folders`` shows, not what can be
    opened), except that ``INBOX`` is case-insensitive (RFC 3501).
    """
    limits = limits or Limits()
    if not isinstance(name, str) or not name or _CONTROL.search(name):
        raise QueryError("not_found")
    wanted = "INBOX" if name.upper() == "INBOX" else name
    for flags, _, listed in _entries(session.list_folders()):
        if listed == wanted and not flags & _UNSELECTABLE:
            return listed
    raise QueryError("not_found")


def open_folder(session: ReadOnlySession, name: str, limits: Limits | None = None) -> OpenFolder:
    """EXAMINE a name that ``resolve_folder`` returned."""
    info = session.examine(name)
    if not isinstance(info, dict):
        raise QueryError("server_error")
    validity, nxt, exists = info.get(b"UIDVALIDITY"), info.get(b"UIDNEXT"), info.get(b"EXISTS")
    if type(validity) is not int or not 1 <= validity <= MAX_UID:
        raise QueryError("server_error")
    if type(exists) is not int or exists < 0:
        raise QueryError("server_error")
    if nxt is None:
        nxt = _uidnext_from_status(session, name)
    if type(nxt) is not int or not 1 <= nxt <= MAX_UID + 1:
        raise QueryError("server_error")
    return OpenFolder(name, validity, nxt, exists)


def _uidnext_from_status(session: ReadOnlySession, name: str) -> object:
    """Servers that omit UIDNEXT from EXAMINE: STATUS has it."""
    try:
        data = session.folder_status(name, ["UIDNEXT"])
    except CommandRejected:
        return None
    return data.get(b"UIDNEXT") if isinstance(data, dict) else None


def open_message_folder(
    session: ReadOnlySession, folder: str, uid: int, uidvalidity: int, limits: Limits
) -> OpenFolder:
    """EXAMINE ``folder`` for the message ``uid`` and check that its UIDVALIDITY is unchanged.

    Bad ``uid`` or ``uidvalidity`` values are ``invalid_input`` before any command; so is a
    folder whose UIDVALIDITY changed, as for a paging cursor.
    """
    if type(uid) is not int or not 1 <= uid <= MAX_UID:
        raise QueryError("invalid_input", detail="uid")
    if type(uidvalidity) is not int or not 1 <= uidvalidity <= MAX_UID:
        raise QueryError("invalid_input", detail="uidvalidity")
    info = open_folder(session, resolve_folder(session, folder, limits), limits)
    if info.uidvalidity != uidvalidity:
        raise QueryError("invalid_input", detail="message_ref no longer matches the mailbox")
    return info
