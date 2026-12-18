"""Folders: listing with counts, validation of a name against LIST, and EXAMINE (T-09, T-14)."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Final

from mailferret.content.invisible import strip_invisible
from mailferret.imap import CommandRejected, GuardedSession, ReadOnlySession
from mailferret.limits import MAX_FOLDER_NAME_BYTES, Limits
from mailferret.query.deadline import Deadline
from mailferret.query.errors import QueryError
from mailferret.query.windows import MAX_UID

_CONTROL: Final = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")
_SPECIAL_USE: Final = frozenset(
    {"\\all", "\\archive", "\\drafts", "\\flagged", "\\junk", "\\sent", "\\trash", "\\important"}
)
_SELECTORS: Final = re.compile("[\ufe00-\ufe0f\U000e0100-\U000e01ef]")
_UNSELECTABLE: Final = frozenset({"\\noselect", "\\nonexistent"})


def display_name(name: str) -> tuple[str, bool]:
    """The name without invisible characters, and whether any went: the form shown and addressed by.

    Invisible: ``Cf`` controls, blank fillers and stray variation selectors (``strip_invisible``).

    The server's own spelling is used only to talk to the server; everything the model reads or
    sends back is this form (A§2.4).
    """
    return strip_invisible(name)


def _fold(key: str) -> str:
    """``key`` without variation selectors, so two names that render alike share one form."""
    return _SELECTORS.sub("", key)


def _asked(name: str) -> str:
    """The key a caller's name asks for: ``INBOX`` in any ASCII case, else the name itself."""
    return "INBOX" if name.isascii() and name.upper() == "INBOX" else name


def _key(listed: str) -> str | None:
    """The key a LIST name answers to, one rule for listing and resolving.

    Only the server's own ``INBOX`` answers to ``INBOX``: a name that cleans to a case or format
    variant of it answers to nothing, so no variant can stand in for it or open it.
    """
    shown = display_name(listed)[0]
    if _asked(shown) == "INBOX":
        return "INBOX" if listed == "INBOX" else None
    return shown


@dataclass(frozen=True, slots=True)
class Folder:
    """``name`` is the display form (untrusted); counts are ``None`` when not asked or unreadable.

    ``selectable`` is false when the folder cannot be opened by that name: the server says so, the
    name has a control character, it is empty once cleaned, it is over `L-41` (then ``name`` is
    cut and ``cut`` set) or another folder has the same cleaned form.
    """

    name: str
    delimiter: str | None
    selectable: bool
    special_use: str | None
    total: int | None = None
    unseen: int | None = None
    stripped: bool = False
    cut: bool = False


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

    @property
    def display(self) -> str:
        """``name`` as shown and as a ref carries it: no ``Cf`` controls or blank fillers."""
        return display_name(self.name)[0]

    @property
    def stripped(self) -> bool:
        return display_name(self.name)[1]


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


def _wellformed(entry: object) -> bool:
    """Flags a tuple of bytes, a delimiter that is ``None`` or one byte, a name that is a str.

    A LIST line with a token too many or too few shifts every token after it, so a name that is
    a ``str`` is not enough.
    """
    if not (isinstance(entry, tuple) and len(entry) == 3):
        return False
    flags, delimiter, name = entry
    return (
        isinstance(flags, tuple)
        and all(isinstance(f, bytes) for f in flags)
        and (delimiter is None or (isinstance(delimiter, bytes) and len(delimiter) == 1))
        and isinstance(name, str)
    )


@dataclass(frozen=True, slots=True)
class FolderEntry:
    """One LIST entry: ``name`` is the server's spelling (for the server only), ``display`` the
    form shown and addressed by, ``attributes`` the lower-cased flags."""

    name: str
    display: str
    delimiter: str | None
    attributes: frozenset[str]


@dataclass(frozen=True, slots=True)
class FolderEntries:
    """Every parsable entry, uncut, and the count of entries that could not be parsed."""

    entries: tuple[FolderEntry, ...]
    skipped: int


def folder_entries(session: GuardedSession, *, special_use: bool = False) -> FolderEntries:
    """All LIST entries; ``special_use`` asks for ``RETURN (SPECIAL-USE)`` instead.

    A caller that must see every entry refuses on ``skipped``: an entry it cannot read may be
    one it would have had to protect.
    """
    listing = session.list_special_use() if special_use else session.list_folders()
    entries: list[FolderEntry] = []
    skipped = 0
    for entry in listing:
        if not _wellformed(entry):
            skipped += 1
            continue
        flags, delimiter, name = entry
        sep = delimiter.decode("ascii", "replace") if delimiter is not None else None
        entries.append(
            FolderEntry(name, display_name(name)[0], sep, frozenset(_flag(f) for f in flags))
        )
    return FolderEntries(tuple(entries), skipped)


def _count(value: object) -> int | None:
    return value if type(value) is int and 0 <= value <= MAX_UID else None


def _ambiguous(entries: list[tuple[frozenset[str], str | None, str]]) -> frozenset[str]:
    """Cleaned forms that more than one openable folder has: none of them may be opened."""
    seen = Counter(
        _fold(key)
        for flags, _, name in entries
        if not flags & _UNSELECTABLE and (key := _key(name)) is not None
    )
    return frozenset(form for form, count in seen.items() if count > 1)


def _distinct(
    entries: list[tuple[frozenset[str], str | None, str]],
) -> list[tuple[frozenset[str], str | None, str]]:
    """One entry per server-side name, so a repeated LIST line is not an ambiguity."""
    found: dict[str, tuple[frozenset[str], str | None, str]] = {}
    for entry in entries:
        found.setdefault(entry[2], entry)
    return list(found.values())


def _cut_name(name: str) -> tuple[str, bool]:
    """``name`` cut to `L-41` bytes at a character boundary."""
    raw = name.encode("utf-8", "replace")
    if len(raw) <= MAX_FOLDER_NAME_BYTES:
        return name, False
    return raw[:MAX_FOLDER_NAME_BYTES].decode("utf-8", "ignore"), True


def list_folders(
    session: ReadOnlySession,
    limits: Limits | None = None,
    *,
    counts: bool = True,
    deadline: Deadline | None = None,
) -> FolderList:
    """At most `L-21` folders; ``truncated`` if more exist or the counts were cut short.

    Names are the display form (no ``Cf`` controls or blank fillers). A name with a control
    character, one over `L-41`, one empty once cleaned and one that shares its cleaned form with
    another folder is listed but not selectable, and is never sent back to the server.
    """
    limits = limits or Limits()
    entries = _distinct(_entries(session.list_folders()))
    ambiguous = _ambiguous(entries)
    truncated = len(entries) > limits.max_folders
    folders: list[Folder] = []
    for flags, delimiter, name in entries[: limits.max_folders]:
        shown, stripped = display_name(name)
        shown, cut = _cut_name(shown)
        control = bool(_CONTROL.search(name))
        server_ok = not flags & _UNSELECTABLE
        key = _key(name)
        openable = server_ok and not (control or cut or not shown or key is None)
        openable = openable and (key is None or _fold(key) not in ambiguous)
        use = next(iter(sorted(flags & _SPECIAL_USE)), None)
        total = unseen = None
        if counts and server_ok and not (control or cut):
            if deadline is not None and deadline.near():
                truncated = True
            else:
                total, unseen = _status(session, name)
        folders.append(Folder(shown, delimiter, openable, use, total, unseen, stripped, cut))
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
    """``name`` (a display form) as LIST knows it, or ``QueryError("not_found")``.

    Nothing else reaches EXAMINE. Exact match over every LIST entry (`L-21` caps what
    ``list_folders`` shows, not what can be opened) on the cleaned form, except that ``INBOX`` is
    case-insensitive in ASCII (RFC 3501) and only the server's own ``INBOX`` answers to it. A name
    with a control character, one over `L-41`, one that two folders share once cleaned and an
    ``INBOX`` variant are not found.
    """
    if not isinstance(name, str) or not name or _CONTROL.search(name):
        raise QueryError("not_found")
    if len(name.encode("utf-8", "replace")) > MAX_FOLDER_NAME_BYTES:
        raise QueryError("not_found")
    wanted = _asked(name)
    keyed = [
        (listed, key)
        for flags, _, listed in _entries(session.list_folders())
        if not flags & _UNSELECTABLE and (key := _key(listed)) is not None
    ]
    found = {listed for listed, key in keyed if key == wanted}
    twins = {listed for listed, key in keyed if _fold(key) == _fold(wanted)}
    if len(found) != 1 or len(twins) != 1:
        raise QueryError("not_found")
    return found.pop()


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
