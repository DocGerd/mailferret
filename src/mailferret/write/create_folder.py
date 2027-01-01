"""The ``create_folder`` operation (A§2.5.6): one ``CREATE`` and ``SUBSCRIBE`` per missing level."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from mailferret.imap import Capabilities, ReadOnlySession
from mailferret.imap.write_grammar import SPECIAL_USES, WriteScope, WriteVerb
from mailferret.imap.write_session import WriteSession
from mailferret.query.deadline import Deadline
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
from mailferret.write.names import Names, is_inbox
from mailferret.write.names import below_trash as _below_trash
from mailferret.write.names import check_path as check_path  # the propose tool imports it here
from mailferret.write.names import check_prefix_listed as _check_prefix_listed
from mailferret.write.names import fold as _fold
from mailferret.write.names import full_names as _names
from mailferret.write.names import listed_below as _listed_below
from mailferret.write.names import taken_names as _taken_names
from mailferret.write.names import too_long as _too_long

STUB: Final = False


@dataclass(frozen=True)
class CreateRequest:
    path: tuple[str, ...]
    create_parents: bool = False
    special_use: str | None = None


def _parent(
    view: folders.FolderView, levels: tuple[str, ...], missing: int, root: str | None
) -> str | None:
    """The nearest existing folder above the ``missing`` last levels."""
    name = levels[-missing - 1] if missing < len(levels) else root
    # A prefix may spell INBOX in another case than LIST does.
    if name is not None and name not in view.entries and is_inbox(name):
        name = "INBOX"
    return name if name in view.entries else None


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
    view: folders.FolderView, names: Names, create_parents: bool, use: str | None
) -> tuple[tuple[str, ...], str | None]:
    """``(the levels to create, the parent)``."""
    missing = tuple(name for name in names.levels if name not in view.entries)
    if not missing:
        raise WriteError("refused", "the folder exists")
    # The prefix is the server's and ``_below_trash`` is quadratic: bound before any scan.
    if any(map(_too_long, missing)):
        raise WriteError("limit_exceeded", "a folder name is too long", "L-41")
    _check_prefix_listed(view, names.root)
    # Also refuses a listed level below an unlisted one, so ``missing`` is the end of the path.
    delimiter = names.delimiter
    if delimiter and any(_listed_below(view, name, delimiter) for name in missing):
        raise WriteError("refused", "the server lists folders below one that it does not list")
    taken = _taken_names(view)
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
