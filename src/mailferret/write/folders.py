"""The folder matrix, the namespaces and the name lookup of the write tools (A§2.5.6).

A ``FolderView`` is one reading of LIST and NAMESPACE, taken at propose and again at recheck.
Lookup by name is ``query.folders.resolve_folder`` over that reading.
"""

from __future__ import annotations

import re
import string
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Final, Literal, cast

from mailferret.imap import (
    Capabilities,
    CommandRejected,
    GuardedSession,
    ReadOnlySession,
    ServerError,
)
from mailferret.imap.write_grammar import wire_name
from mailferret.limits import MAX_FOLDER_NAME_BYTES
from mailferret.query.errors import QueryError
from mailferret.query.folders import FolderEntry, display_name, folder_entries, resolve_folder
from mailferret.write.api import WriteError, WritePolicy
from mailferret.write.names import fold

Use = Literal["source", "target", "delete", "create_below", "rename"]

_TRASH: Final = "\\trash"
_KEPT: Final = frozenset({"\\sent", "\\drafts", "\\junk", "\\archive"})
_VIEWS: Final = frozenset({"\\all", "\\flagged", "\\important"})
_UNSELECTABLE: Final = frozenset({"\\noselect", "\\nonexistent"})
_NOINFERIORS: Final = "\\noinferiors"
# Only widens protection: names that differ in variation selectors render alike.
_SELECTORS: Final = re.compile("[\ufe00-\ufe0f\U000e0100-\U000e01ef]")
_ASCII_LOWER: Final = str.maketrans(string.ascii_uppercase, string.ascii_lowercase)
_MAX_NUMBER: Final = 2**32 - 1


def _refused(rule: str) -> WriteError:
    return WriteError("refused", rule)


@dataclass(frozen=True)
class Namespace:
    prefix: str
    delimiter: str | None
    personal: bool


def _namespaces(session: GuardedSession) -> tuple[Namespace, ...]:
    unreadable = _refused("the server's namespaces cannot be read")
    try:
        answer = session.namespace()
    except (CommandRejected, ServerError):
        raise unreadable from None
    if not isinstance(answer, tuple) or len(answer) != 3:
        raise unreadable
    found: list[Namespace] = []
    for index, group in enumerate(answer):
        if group is None:
            continue
        if not isinstance(group, tuple):
            raise unreadable
        for entry in group:
            if not (isinstance(entry, tuple) and len(entry) == 2):
                raise unreadable
            prefix, delimiter = entry
            # imapclient gives "" for a non-ASCII delimiter: the bare root would not be found.
            readable = delimiter is None or (
                isinstance(delimiter, str) and delimiter != "" and delimiter.isascii()
            )
            if not isinstance(prefix, str) or not readable:
                raise unreadable
            found.append(Namespace(prefix, delimiter, index == 0))
    return tuple(found)


def _bucket(name: str) -> str:
    """The same for every listed name ``resolve_folder`` could weigh for ``name``; wider is safe."""
    shown = _SELECTORS.sub("", name)
    return "INBOX" if shown.isascii() and shown.upper() == "INBOX" else shown


class _Listing:
    """What ``resolve_folder`` reads of a session, answered from the view."""

    def __init__(self, entries: Sequence[FolderEntry]) -> None:
        self._rows = [
            (
                tuple(a.encode("utf-8", "replace") for a in sorted(e.attributes)),
                e.delimiter,
                e.name,
            )
            for e in entries
        ]

    def list_folders(self) -> list[Any]:
        return self._rows


class FolderView:
    """Every listed folder, keyed by the server's spelling. ``notes`` are fixed codes."""

    def __init__(
        self,
        entries: Sequence[FolderEntry],
        namespaces: tuple[Namespace, ...] | None,
        policy: WritePolicy,
        *,
        special_use: bool = False,
    ) -> None:
        self.special_use = special_use
        self.entries = {entry.name: entry for entry in entries}
        self.namespaces = namespaces
        self.policy = policy
        # Only the rows in here are judged, by ``resolve_folder`` itself.
        self._buckets: dict[str, list[FolderEntry]] = {}
        for entry in self.entries.values():
            self._buckets.setdefault(_bucket(entry.display), []).append(entry)
        self._delimiters = frozenset(e.delimiter for e in self.entries.values() if e.delimiter)
        missing = any(
            not any(self._same(e.display, wanted, e.delimiter) for e in entries)
            for wanted in policy.protected_folders
        )
        self.notes: tuple[str, ...] = ("protected_folder_missing",) if missing else ()

    def lost_capability(self, capabilities: Capabilities) -> bool:
        """Is NAMESPACE or SPECIAL-USE of this reading gone? Its rules would go unchecked."""
        return (self.namespaces is not None and not capabilities.namespace) or (
            self.special_use and not capabilities.special_use
        )

    def find(self, name: str) -> str:
        """The server's spelling of the folder shown as ``name``, else ``not_found``."""
        listing = cast(ReadOnlySession, _Listing(self._buckets.get(_bucket(name), ())))
        try:
            return resolve_folder(listing, name, self.policy.limits)
        except QueryError:
            raise WriteError("not_found", "no folder answers to that name") from None

    def selectable(self, name: str) -> bool:
        entry = self.entries[name]
        if entry.attributes & _UNSELECTABLE:
            return False
        if len(name.encode("utf-8", "surrogatepass")) > MAX_FOLDER_NAME_BYTES:
            return False
        try:
            return self.find(entry.display) == name
        except WriteError:
            return False

    def personal(self, name: str) -> bool:
        """The namespace rule for a listed folder or a name to be created."""
        if self.namespaces is None or name == "INBOX":
            return True
        return all(self._personal(form) for form in {name, display_name(name)[0]})

    def _personal(self, name: str) -> bool:
        best, mine = -1, False
        for space in self.namespaces or ():
            prefix, asked = space.prefix, name
            if not space.personal:
                prefix, asked = prefix.translate(_ASCII_LOWER), name.translate(_ASCII_LOWER)
            bare = prefix.removesuffix(space.delimiter) if space.delimiter else prefix
            if not (asked.startswith(prefix) or asked == bare):
                continue
            if len(prefix) > best:
                best, mine = len(prefix), space.personal
            elif len(prefix) == best:
                mine = mine and space.personal
        return mine

    def personal_prefix(self) -> str:
        """The first personal prefix; empty without NAMESPACE."""
        if self.namespaces is None:
            return ""
        for space in self.namespaces:
            if space.personal:
                return space.prefix
        raise _refused("the server names no personal namespace")

    @property
    def delimiter(self) -> str | None:
        """The one hierarchy delimiter of the listed folders; None only if no folder has one."""
        found = {e.delimiter for e in self.entries.values() if e.delimiter is not None}
        if len(found) > 1:
            raise _refused("the server uses several hierarchy delimiters")
        return found.pop() if found else None

    def known_delimiters(self) -> set[str]:
        """Every delimiter LIST or NAMESPACE names."""
        named = {s.delimiter for s in self.namespaces or () if s.delimiter}
        return named | self._delimiters

    @staticmethod
    def _comparable(name: str, delimiter: str | None) -> str:
        shown = _SELECTORS.sub("", display_name(name)[0])
        head, sep, tail = shown.partition(delimiter) if delimiter else (shown, "", "")
        if head.isascii() and head.upper() == "INBOX":
            head = "INBOX"
        return head + sep + tail

    def _same(self, name: str, other: str, delimiter: str | None) -> bool:
        return self._comparable(name, delimiter) == self._comparable(other, delimiter)

    def protected(self, name: str, delimiter: str | None = None) -> bool:
        """Is ``name`` a protected folder or below one? Without ``delimiter``, any known one."""
        delimiters = {delimiter} if delimiter is not None else self.known_delimiters()
        for wanted in self.policy.protected_folders:
            for sep in delimiters or {""}:
                shown, root = self._comparable(name, sep), self._comparable(wanted, sep)
                if shown == root or (bool(sep) and shown.startswith(root + sep)):
                    return True
        return False

    def is_trash(self, name: str) -> bool:
        entry = self.entries[name]
        configured = self.policy.trash_folder
        return _TRASH in entry.attributes or (
            configured is not None and self._same(entry.display, configured, entry.delimiter)
        )

    def check(self, name: str, use: Use, operation: str) -> None:
        """The folder matrix for the listed server name ``name``; the strictest row counts."""
        entry = self.entries.get(name)
        if entry is None:
            raise WriteError("not_found", "no folder answers to that name")
        attributes = entry.attributes
        if name == "INBOX" and use == "delete":
            raise _refused("INBOX cannot be deleted")
        if use == "rename" and fold(name) == fold("INBOX"):
            raise _refused("INBOX cannot be renamed")
        if self.is_trash(name) and not (
            (use == "source" and operation == "move") or (use == "target" and operation == "trash")
        ):
            raise _refused("the Trash folder allows only move out of it and trash into it")
        if attributes & _KEPT and use == "delete":
            raise _refused("a special-use folder cannot be deleted")
        if attributes & _KEPT and use == "rename":
            raise _refused("a special-use folder cannot be renamed")
        if attributes & _VIEWS:
            raise _refused("a virtual view folder cannot be used")
        if self.protected(entry.display, entry.delimiter):
            raise _refused("the folder is protected or below a protected folder")
        if not self.personal(name):
            raise _refused("the folder is outside the personal namespace")
        if not self.selectable(name):
            raise _refused("the folder cannot be selected")
        if _NOINFERIORS in attributes and use == "create_below":
            raise _refused("the folder allows no folders below it")

    def check_new(self, name: str) -> None:
        """The rules a name to be created must pass, listed or not; the parent has ``check``."""
        if not self.personal(name):
            raise _refused("the folder is outside the personal namespace")
        if self.protected(name):
            raise _refused("the folder is protected or below a protected folder")


def load_view(session: GuardedSession, policy: WritePolicy) -> FolderView:
    """Both LISTs merged by server name (RFC 6154 makes attributes optional in the plain one),
    and NAMESPACE. An entry that cannot be read refuses, since it may be one to protect."""
    unreadable = _refused("the folder list cannot be read")
    asked = (False, True) if session.capabilities.special_use else (False,)
    merged: dict[str, FolderEntry] = {}
    for special_use in asked:
        try:
            listing = folder_entries(session, special_use=special_use)
        except (CommandRejected, ServerError):
            raise unreadable from None
        if listing.skipped:
            raise unreadable
        for entry in listing.entries:
            # A child is found by the delimiter: a lost or replaced one hides it.
            if entry.delimiter is not None and not entry.delimiter.isascii():
                raise unreadable
            known = merged.get(entry.name)
            if known is not None:
                if known.delimiter != entry.delimiter:
                    raise unreadable
                entry = FolderEntry(
                    known.name,
                    known.display,
                    known.delimiter,
                    known.attributes | entry.attributes,
                )
            merged[entry.name] = entry
    namespaces = _namespaces(session) if session.capabilities.namespace else None
    return FolderView(
        tuple(merged.values()),
        namespaces,
        policy,
        special_use=session.capabilities.special_use,
    )


def resolve_trash(view: FolderView) -> tuple[str, Literal["config", "server"]]:
    """The Trash folder's server name and how it was found; never by guessing a name."""
    configured = view.policy.trash_folder
    source: Literal["config", "server"] = "config" if configured is not None else "server"
    if configured is not None:
        try:
            name = view.find(configured)
        except WriteError:
            raise _refused("the trash_folder of the config does not exist") from None
    else:
        marked = [n for n, e in view.entries.items() if _TRASH in e.attributes]
        if len(marked) != 1:
            raise _refused("the server does not name one Trash folder; set trash_folder")
        name = marked[0]
    # The config compares trash_folder with protected_folders as text only.
    view.check(name, "target", "trash")
    return name, source


def affected_folders(view: FolderView, source: str, bound: int) -> tuple[str, ...]:
    """What renaming ``source`` takes along, itself first, or the refusal (A§2.5.6).

    ``bound`` is `L-104`.
    """
    entry = view.entries.get(source)
    if entry is None:
        raise WriteError("not_found", "no folder answers to that name")
    if entry.delimiter is None:
        raise _refused("the server gives no hierarchy delimiter for the folder")
    delimiters = view.known_delimiters()
    # ``Work/`` would hide ``Work/a`` from both searches below.
    if source.endswith(tuple(delimiters)):
        raise _refused("the folder's name ends with a hierarchy delimiter")
    start = source + entry.delimiter
    affected = (source, *sorted(name for name in view.entries if name.startswith(start)))
    if len(affected) > bound:
        raise WriteError("limit_exceeded", "too many folders would be renamed", "L-104")

    def looks_below(name: str, above: str) -> bool:
        shown, root = fold(name), fold(above)
        return any(shown.startswith(root + fold(sep)) for sep in delimiters)

    def in_subtree(name: str) -> bool:
        return fold(name) == fold(entry.display) or looks_below(name, entry.display)

    trash = view.policy.trash_folder
    for key, names in (
        ("protected_folders", view.policy.protected_folders),
        ("trash_folder", () if trash is None else (trash,)),
    ):
        if any(map(in_subtree, names)):
            raise _refused(f"a folder named in {key} would be renamed")
    if any(
        looks_below(other.display, entry.display)
        for name, other in view.entries.items()
        if name not in affected
    ):
        raise _refused("the server lists a folder that only looks like it is below this one")
    for name in affected:
        if "\\haschildren" in view.entries[name].attributes and not any(
            other.startswith(name + entry.delimiter) for other in affected
        ):
            raise _refused("the folders below cannot all be listed")
    for name in affected:
        view.check(name, "rename", "rename_folder")
    return affected


def _names(mailbox: bytes, name: str, wire: bytes) -> bool:
    """Does a STATUS answer for ``mailbox`` name the folder ``name``? Bytes only."""
    if mailbox == wire or (wire.upper() == b"INBOX" and mailbox.upper() == b"INBOX"):
        return True
    # An ASCII UTF-8 form can be the modified UTF-7 of another folder (``A&-B``).
    utf8 = name.encode("utf-8")
    return not utf8.isascii() and mailbox == utf8


def folder_status(session: GuardedSession, name: str, items: Sequence[str]) -> dict[str, int]:
    """Every asked STATUS value of the folder ``name``, or ``refused``.

    Every answer must name that folder and all must agree (T-34).
    """
    unreadable = _refused("the folder's status cannot be read")
    try:
        wire = wire_name(name)
        answers = session.status_answers(name, list(items))
    except (ValueError, CommandRejected, ServerError):
        raise unreadable from None
    data: dict[bytes, Any] | None = None
    for mailbox, pairs in answers:
        if not _names(mailbox, name, wire) or len(pairs) % 2:
            raise unreadable
        values: dict[bytes, Any] = {}
        for item, value in zip(pairs[::2], pairs[1::2], strict=True):
            if not isinstance(item, bytes) or values.setdefault(item.upper(), value) != value:
                raise unreadable
        if data is not None and values != data:
            raise unreadable
        data = values
    if data is None:
        raise unreadable
    found: dict[str, int] = {}
    for asked in items:
        number = data.get(asked.encode("ascii"))
        low = 0 if asked in ("MESSAGES", "UNSEEN", "RECENT") else 1
        if type(number) is not int or not low <= number <= _MAX_NUMBER:
            raise unreadable
        found[asked] = number
    return found
