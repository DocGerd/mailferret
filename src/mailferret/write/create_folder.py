"""The ``create_folder`` operation (A§2.5.6): one ``CREATE`` and ``SUBSCRIBE`` per missing level."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from mailferret.imap import Capabilities, ReadOnlySession
from mailferret.imap.write_grammar import SPECIAL_USES, WriteScope, WriteVerb
from mailferret.imap.write_session import WriteSession
from mailferret.limits import MAX_CREATE_FOLDER_LEVELS, MAX_FOLDER_NAME_BYTES
from mailferret.query.deadline import Deadline
from mailferret.query.folders import display_name
from mailferret.write import folders
from mailferret.write.api import (
    FolderRef,
    FolderState,
    Outcome,
    OutcomeKind,
    Plan,
    Run,
    WriteError,
    WritePolicy,
)

STUB: Final = False

_FORBIDDEN: Final = frozenset('*%"\\')
# Controls, lone surrogates, line and paragraph separators.
_BROKEN: Final = frozenset({"Cc", "Cs", "Zl", "Zp"})
_SELECTORS: Final = re.compile("[\ufe00-\ufe0f\U000e0100-\U000e01ef]")


@dataclass(frozen=True)
class CreateRequest:
    path: tuple[str, ...]
    create_parents: bool = False
    special_use: str | None = None


def _bad_level(level: str) -> bool:
    """``.``, ``..`` and a leading ``~`` mean a directory or a home to some servers."""
    return (
        level in ("", ".", "..")
        or level.startswith("~")
        or level != level.strip()
        or any(c in _FORBIDDEN or unicodedata.category(c) in _BROKEN for c in level)
        or display_name(level)[0] != level
        or not unicodedata.is_normalized("NFC", level)
    )


def _too_long(name: str) -> bool:
    return len(name.encode("utf-8", "surrogatepass")) > MAX_FOLDER_NAME_BYTES


def check_path(path: Sequence[str]) -> None:
    """Every rule that needs no server."""
    if len(path) > MAX_CREATE_FOLDER_LEVELS:
        raise WriteError("limit_exceeded", "too many folder levels", "L-100")
    for level in path:
        if _too_long(level):
            raise WriteError("limit_exceeded", "a folder name is too long", "L-41")
    if not path or path[0].startswith("#") or any(map(_bad_level, path)):
        raise WriteError("invalid_input", "a folder name in the path is not allowed")


def _fold(name: str) -> str:
    """Equal for names that differ only in case or in what A§2.4 strips."""
    shown = _SELECTORS.sub("", display_name(name)[0])
    return unicodedata.normalize("NFC", shown.casefold())


@dataclass(frozen=True)
class _Names:
    """``levels``: the full name of each level below the personal prefix. ``root``: the folder
    the prefix names, if there is a prefix."""

    levels: tuple[str, ...]
    root: str | None
    delimiter: str | None


def _names(view: folders.FolderView, path: tuple[str, ...]) -> _Names:
    delimiter = view.delimiter
    separators = {delimiter, *(space.delimiter for space in view.namespaces or ())}
    if any(sep and sep in level for sep in separators for level in path):
        raise WriteError("invalid_input", "a folder name in the path holds a hierarchy delimiter")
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
    elif _fold(joined) == _fold(root) or _fold(joined).startswith(_fold(prefix)):
        raise WriteError("refused", "the path looks like the personal namespace prefix")
    else:
        rest = joined
    if not rest:
        raise WriteError("refused", "the folder exists")
    parts = rest.split(delimiter) if delimiter else [rest]
    levels = tuple(prefix + (delimiter or "").join(parts[: n + 1]) for n in range(len(parts)))
    return _Names(levels, root or None, delimiter)


def _is_inbox(name: str) -> bool:
    return name.isascii() and name.upper() == "INBOX"


def _parent(
    view: folders.FolderView, levels: tuple[str, ...], missing: int, root: str | None
) -> str | None:
    """The nearest existing folder above the ``missing`` last levels."""
    name = levels[-missing - 1] if missing < len(levels) else root
    # A prefix may spell INBOX in another case than LIST does.
    if name is not None and name not in view.entries and _is_inbox(name):
        name = "INBOX"
    return name if name in view.entries else None


def _below_trash(view: folders.FolderView, name: str) -> bool:
    """Is any ancestor of ``name``, listed or not, a Trash folder?"""
    delimiters = {view.delimiter, *(space.delimiter for space in view.namespaces or ())}
    configured = view.policy.trash_folder
    ancestors = (name[:at] for at, char in enumerate(name) if char in delimiters)
    return any(
        (configured is not None and _fold(above) == _fold(configured))
        or (above in view.entries and view.is_trash(above))
        for above in ancestors
    )


def _attribute(use: str) -> str:
    """As ``FolderEntry.attributes`` spells it."""
    return SPECIAL_USES[use].lower()


def _can_set_use(capabilities: Capabilities) -> bool:
    """``SPECIAL-USE`` too: without it a holder or the new attribute may not be listed."""
    return capabilities.create_special_use and capabilities.special_use


def _check_use(view: folders.FolderView, leaf: str, use: str) -> None:
    # A server may move the use, which would strip the holder's delete protection.
    attribute = _attribute(use)
    if any(attribute in entry.attributes for entry in view.entries.values()):
        raise WriteError("refused", "a folder with this special use exists")
    trash = view.policy.trash_folder
    if trash is not None and _fold(leaf) == _fold(trash):
        raise WriteError("refused", "the configured Trash folder gets no special use")


def _check_rules(
    view: folders.FolderView, names: _Names, create_parents: bool, use: str | None
) -> tuple[tuple[str, ...], str | None]:
    """``(the levels to create, the parent)``."""
    missing = tuple(name for name in names.levels if name not in view.entries)
    if not missing:
        raise WriteError("refused", "the folder exists")
    # The prefix is the server's and ``_below_trash`` is quadratic: bound before any scan.
    if any(map(_too_long, missing)):
        raise WriteError("limit_exceeded", "a folder name is too long", "L-41")
    root = names.root
    # CREATE below an unlisted prefix folder may create it too, unasked and not shown.
    if root and root not in view.entries and not _is_inbox(root):
        raise WriteError("refused", "the server does not list the personal namespace's folder")
    # Also refuses a listed level below an unlisted one, so ``missing`` is the end of the path.
    if names.delimiter and any(
        _fold(entry.display).startswith(_fold(name) + names.delimiter)
        for name in missing
        for entry in view.entries.values()
    ):
        raise WriteError("refused", "the server lists folders below one that it does not list")
    taken = {_fold(entry.display) for entry in view.entries.values()} | {_fold("INBOX")}
    # Ahead of create_parents, which cannot help against a look-alike.
    if any(_fold(name) in taken for name in missing):
        raise WriteError("refused", "a folder with a look-alike name exists")
    if len(missing) > 1 and not create_parents:
        raise WriteError("refused", "a parent folder is missing and create_parents was not set")
    for name in missing:
        view.check_new(name)
        if _below_trash(view, name):
            raise WriteError("refused", "no folder can be created below the Trash folder")
    parent = _parent(view, names.levels, len(missing), names.root)
    if parent is not None:
        view.check(parent, "create_below", "create_folder")
    if use is not None:
        _check_use(view, missing[-1], use)
    return missing, parent


@dataclass(frozen=True, kw_only=True)
class CreatePlan(Plan):
    """Bound: ``names`` (every level), the ``levels`` of it to create and the ``parent``."""

    path: tuple[str, ...]
    create_parents: bool
    names: tuple[str, ...]
    levels: tuple[str, ...]
    parent: str | None
    root: str | None
    special_use: str | None


def _changed() -> WriteError:
    return WriteError("state_changed", "the mailbox changed since the proposal")


class CreateFolder:
    name: Final = "create_folder"

    def plan(
        self,
        session: ReadOnlySession,
        request: CreateRequest,
        policy: WritePolicy,
        deadline: Deadline,
    ) -> CreatePlan:
        check_path(request.path)
        use = request.special_use
        if use is not None:
            if use not in SPECIAL_USES:
                raise WriteError("invalid_input", "that special use cannot be set")
            if not _can_set_use(session.capabilities):
                raise WriteError("refused", "the server cannot set a special use")
        view = folders.load_view(session, policy)
        names = _names(view, request.path)
        levels, parent = _check_rules(view, names, request.create_parents, use)
        return CreatePlan(
            policy=policy,
            view=view,
            folders=tuple(
                FolderRef("create", name, use if name == levels[-1] else None) for name in levels
            ),
            count=len(levels),
            path=request.path,
            create_parents=request.create_parents,
            names=names.levels,
            levels=levels,
            parent=parent,
            root=names.root,
            special_use=use,
        )

    def recheck(self, session: WriteSession, plan: CreatePlan) -> None:
        if plan.special_use is not None and not _can_set_use(session.capabilities):
            raise _changed()
        view = folders.load_view(session, plan.policy)
        missing = tuple(name for name in plan.names if name not in view.entries)
        if (
            missing != plan.levels
            or _parent(view, plan.names, len(plan.levels), plan.root) != plan.parent
        ):
            raise _changed()
        try:
            names = _names(view, plan.path)
        except WriteError:
            raise _changed() from None
        if names.levels != plan.names or names.root != plan.root:
            raise _changed()
        _check_rules(view, names, plan.create_parents, plan.special_use)

    def scope(self, plan: CreatePlan) -> WriteScope:
        return WriteScope.create(plan.levels, plan.special_use)

    def apply(self, run: Run, plan: CreatePlan) -> Outcome:
        states = dict.fromkeys(plan.levels, "not_created")
        notes: list[str] = []
        for step in run.session.scope.steps:
            status = run.send(step).status
            if step.verb is WriteVerb.CREATE and status in ("ok", "unknown"):
                states[str(step.name)] = "created" if status == "ok" else "unknown"
            elif step.verb is WriteVerb.SUBSCRIBE and status == "refused":
                notes.append("subscribe_failed")
        created = sum(state == "created" for state in states.values())
        outcome: OutcomeKind = "partial" if created else "not_done"
        if created == len(plan.levels):
            outcome = self._read_back(run, plan, states, notes)
        return Outcome(
            outcome,
            folders=tuple(FolderState(name, state) for name, state in states.items()),
            notes=tuple(dict.fromkeys(notes)),
        )

    def _read_back(
        self, run: Run, plan: CreatePlan, states: dict[str, str], notes: list[str]
    ) -> OutcomeKind:
        """``done`` only if LIST shows every level, and the last with the asked special use.

        Never raises: the commands were sent.
        """
        if run.lost:
            return "unknown"
        try:
            listed = folders.load_view(run.session, plan.policy).entries
        except Exception:
            notes.append("read_back_failed")
            return "unknown"
        absent = [name for name in plan.levels if name not in listed]
        if not absent:
            use = plan.special_use
            if use is None or _attribute(use) in listed[plan.levels[-1]].attributes:
                return "done"
            notes.append("special_use_not_listed")
            return "unknown"
        states.update(dict.fromkeys(absent, "unknown"))
        notes.append("not_listed")
        return "unknown"


OPERATION: Final = CreateFolder()
