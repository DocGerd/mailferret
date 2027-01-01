"""The rules for new folder names: levels, prefix, look-alikes, Trash (A§2.5.6)."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from mailferret.limits import MAX_CREATE_FOLDER_LEVELS, MAX_FOLDER_NAME_BYTES
from mailferret.query.folders import display_name
from mailferret.write.api import WriteError

if TYPE_CHECKING:
    from mailferret.write import folders

_FORBIDDEN: Final = frozenset('*%"\\')
# Controls, lone surrogates, line and paragraph separators.
_BROKEN: Final = frozenset({"Cc", "Cs", "Zl", "Zp"})
_SELECTORS: Final = re.compile("[\ufe00-\ufe0f\U000e0100-\U000e01ef]")


def bad_level(level: str) -> bool:
    """``.``, ``..`` and a leading ``~`` mean a directory or a home to some servers."""
    return (
        level in ("", ".", "..")
        or level.startswith("~")
        or level != level.strip()
        or any(c in _FORBIDDEN or unicodedata.category(c) in _BROKEN for c in level)
        or display_name(level)[0] != level
        or not unicodedata.is_normalized("NFC", level)
    )


def too_long(name: str) -> bool:
    return len(name.encode("utf-8", "surrogatepass")) > MAX_FOLDER_NAME_BYTES


def check_path(path: Sequence[str]) -> None:
    """Every rule that needs no server."""
    if len(path) > MAX_CREATE_FOLDER_LEVELS:
        raise WriteError("limit_exceeded", "too many folder levels", "L-100")
    for level in path:
        if too_long(level):
            raise WriteError("limit_exceeded", "a folder name is too long", "L-41")
    if not path or path[0].startswith("#") or any(map(bad_level, path)):
        raise WriteError("invalid_input", "a folder name in the path is not allowed")


def fold(name: str) -> str:
    """Equal for names that differ only in case or in what A§2.4 strips."""
    shown = _SELECTORS.sub("", display_name(name)[0])
    return unicodedata.normalize("NFC", shown.casefold())


@dataclass(frozen=True)
class Names:
    """``levels``: the full name of each level below the personal prefix. ``root``: the folder
    the prefix names, if there is a prefix."""

    levels: tuple[str, ...]
    root: str | None
    delimiter: str | None


def check_no_delimiter(view: folders.FolderView, path: Sequence[str]) -> None:
    delimiter = view.delimiter
    separators = {delimiter, *(space.delimiter for space in view.namespaces or ())}
    if any(sep and sep in level for sep in separators for level in path):
        raise WriteError("invalid_input", "a folder name in the path holds a hierarchy delimiter")


def full_names(view: folders.FolderView, path: tuple[str, ...]) -> Names:
    check_no_delimiter(view, path)
    delimiter = view.delimiter
    if delimiter is None and len(path) > 1:
        raise WriteError("refused", "the server has no folder hierarchy")
    prefix = view.personal_prefix()
    # With no delimiter in LIST, the prefix folder is still found by the namespace's own.
    spaces = (space.delimiter for space in view.namespaces or () if space.prefix == prefix)
    end = delimiter or next(spaces, None)
    if prefix and end and not prefix.endswith(end):
        raise WriteError("refused", "the personal namespace does not end at a level")
    root = prefix.removesuffix(end) if end else prefix
    joined = (delimiter or "").join(path)
    if joined.startswith(prefix):
        rest = joined[len(prefix) :]
    elif fold(joined) == fold(root) or fold(joined).startswith(fold(prefix)):
        raise WriteError("refused", "the path looks like the personal namespace prefix")
    else:
        rest = joined
    if not rest:
        raise WriteError("refused", "the folder exists")
    parts = rest.split(delimiter) if delimiter else [rest]
    levels = tuple(prefix + (delimiter or "").join(parts[: n + 1]) for n in range(len(parts)))
    return Names(levels, root or None, delimiter)


def is_inbox(name: str) -> bool:
    return name.isascii() and name.upper() == "INBOX"


def check_prefix_listed(view: folders.FolderView, root: str | None) -> None:
    """``root``: the folder the personal prefix names, if there is a prefix."""
    # CREATE below an unlisted prefix folder may create it too, unasked and not shown.
    if root and root not in view.entries and not is_inbox(root):
        raise WriteError("refused", "the server does not list the personal namespace's folder")


def listed_below(view: folders.FolderView, name: str, delimiter: str) -> bool:
    """Does LIST show a folder below ``name`` or below one that looks like it?"""
    start = fold(name) + fold(delimiter)
    return any(fold(entry.display).startswith(start) for entry in view.entries.values())


def taken_names(view: folders.FolderView) -> frozenset[str]:
    """The folded form of every listed folder and of ``INBOX``."""
    return frozenset(fold(entry.display) for entry in view.entries.values()) | {fold("INBOX")}


def below_trash(view: folders.FolderView, name: str) -> bool:
    """Is any ancestor of ``name``, listed or not, a Trash folder?"""
    delimiters = {view.delimiter, *(space.delimiter for space in view.namespaces or ())}
    configured = view.policy.trash_folder
    ancestors = (name[:at] for at, char in enumerate(name) if char in delimiters)
    return any(
        (configured is not None and fold(above) == fold(configured))
        or (above in view.entries and view.is_trash(above))
        for above in ancestors
    )
