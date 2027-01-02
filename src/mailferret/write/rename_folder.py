"""The ``rename_folder`` operation (A§2.5.6, T-35): one ``RENAME``, proven by LIST."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Final

from mailferret.imap import CommandRejected, GuardedSession, ReadOnlySession, ServerError
from mailferret.imap.write_grammar import WriteScope, WriteVerb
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
from mailferret.write.folders import FolderView
from mailferret.write.names import (
    bad_level,
    below_trash,
    check_no_delimiter,
    check_prefix_listed,
    fold,
    full_names,
    is_inbox,
    listed_below,
    taken_names,
    too_long,
)

STUB: Final = False

_NOTE: Final = "names_elsewhere_not_updated"
_NO_TRASH_NOTE: Final = "trash_folder_missing"
_TRASH: Final = "\\trash"


@dataclass(frozen=True)
class RenameRequest:
    """``folder`` and ``new_parent`` as ``list_folders`` shows them."""

    folder: str
    new_name: str | None = None
    new_parent: str | None = None
    to_top_level: bool = False


@dataclass(frozen=True, kw_only=True)
class RenamePlan(Plan):
    """Bound: every field but ``request`` and ``seen``."""

    request: RenameRequest
    source: str
    target: str
    delimiter: str
    prefix: str
    parent: str | None
    names: tuple[str, ...]
    validities: tuple[int, ...]
    subscribed: tuple[str, ...]
    seen: set[str] = field(default_factory=set)
    """What the LIST of the recheck showed."""


def _refused(rule: str) -> WriteError:
    return WriteError("refused", rule)


def _changed() -> WriteError:
    return WriteError("state_changed", "the mailbox changed since the proposal")


def _long() -> WriteError:
    return WriteError("limit_exceeded", "a folder name is too long", "L-41")


def _bad_name() -> WriteError:
    return WriteError("invalid_input", "the new folder name is not allowed")


def check_request(request: RenameRequest) -> None:
    """Every rule that needs no server."""
    if request.new_parent is not None and request.to_top_level:
        raise WriteError("invalid_input", "give new_parent or to_top_level, not both")
    if request.new_name is None and request.new_parent is None and not request.to_top_level:
        raise WriteError("invalid_input", "no change was asked")
    if request.new_name is not None:
        if too_long(request.new_name):
            raise _long()
        if bad_level(request.new_name):
            raise _bad_name()


def _leaf(request: RenameRequest, source: str, delimiter: str) -> str:
    return request.new_name if request.new_name is not None else source.rpartition(delimiter)[2]


def _check_leaf(view: FolderView, leaf: str) -> None:
    """A kept last level passes the same list as a new one."""
    if bad_level(leaf):
        raise _bad_name()
    check_no_delimiter(view, (leaf,))


def _above(name: str, delimiter: str) -> str | None:
    return name.rpartition(delimiter)[0] if delimiter in name else None


def _listed_parent(view: FolderView, target: str, delimiter: str) -> str | None:
    above = _above(target, delimiter)
    # A prefix may spell INBOX in another case than LIST does.
    if above is not None and above not in view.entries and is_inbox(above):
        above = "INBOX"
    return above if above in view.entries else None


def _is_top(view: FolderView, above: str | None, delimiter: str) -> bool:
    prefix = view.personal_prefix()
    return above is None or (prefix != "" and above == prefix.removesuffix(delimiter))


def _check_parent(view: FolderView, target: str, delimiter: str) -> None:
    """The parent is never created; at the top level the prefix folder's rules count."""
    above = _above(target, delimiter)
    if above is None:
        return
    if above.endswith(tuple(view.known_delimiters())):
        raise _refused("the parent's name ends with a hierarchy delimiter")
    listed = _listed_parent(view, target, delimiter)
    if _is_top(view, above, delimiter):
        check_prefix_listed(view, above)
    elif listed is None:
        raise _refused("the parent folder is not listed; create it first")
    if listed is not None:
        if view.entries[listed].delimiter != delimiter:
            raise _refused("the parent folder allows no folders below it")
        view.check(listed, "create_below", "rename_folder")


def _check_prefix_folders(
    view: FolderView, source: str, new: Sequence[str], delimiter: str
) -> None:
    """A namespace's folder is neither moved, listed or not, nor taken."""
    root = fold(source)
    below = tuple(root + fold(sep) for sep in view.known_delimiters() | {delimiter})
    taken = {fold(name) for name in new}
    for space in view.namespaces or ():
        bare = space.prefix.removesuffix(space.delimiter) if space.delimiter else space.prefix
        if not bare:
            continue
        shown = fold(bare)
        if shown == root or shown.startswith(below) or shown in taken:
            raise _refused("the folder of a namespace prefix would be renamed or taken")


def _check_rules(
    view: FolderView, request: RenameRequest, source: str, target: str, delimiter: str
) -> tuple[str, ...]:
    """Every rule that needs the server; the affected folders, ``source`` first."""
    policy = view.policy
    names = folders.affected_folders(view, source, policy.max_rename_folders)
    new = tuple(target + name[len(source) :] for name in names)
    # Ahead of the checks below, some of which are quadratic in the length.
    if any(map(too_long, new)):
        raise _long()
    leaf = _leaf(request, source, delimiter)
    _check_leaf(view, leaf)
    above = _above(target, delimiter)
    if _is_top(view, above, delimiter):
        if leaf.startswith("#"):
            raise _bad_name()
        full_names(view, (leaf,))
    _check_parent(view, target, delimiter)
    if (
        _above(source, delimiter) != above
        and policy.trash_folder is None
        and not any(
            _TRASH in entry.attributes and view.personal(name)
            for name, entry in view.entries.items()
        )
    ):
        raise _refused(
            "no Trash folder is named, so a folder cannot change its parent; set trash_folder"
        )
    if fold(target) in taken_names(view):
        raise _refused("a folder with the new name or a look-alike exists")
    if listed_below(view, target, delimiter):
        raise _refused("the server lists folders below the new name")
    _check_prefix_folders(view, source, new, delimiter)
    trash = None if policy.trash_folder is None else fold(policy.trash_folder)
    for name in new:
        view.check_new(name)
        if fold(name) == trash:
            raise _refused("a folder cannot take the name of trash_folder")
        if below_trash(view, name):
            raise _refused("no folder can be renamed within or into the Trash folder")
    return names


def _subscribed(session: GuardedSession) -> frozenset[str]:
    unreadable = _refused("the subscribed folders cannot be read")
    try:
        rows = session.list_subscribed()
    except (CommandRejected, ServerError):
        raise unreadable from None
    names: set[str] = set()
    for row in rows:
        # A line with a token too many or too few shifts every token after it.
        if not (
            isinstance(row, tuple)
            and len(row) == 3
            and isinstance(row[0], tuple)
            and (row[1] is None or (isinstance(row[1], bytes) and len(row[1]) == 1))
            and isinstance(row[2], str)
        ):
            raise unreadable
        names.add(row[2])
    return frozenset(names)


def _uidvalidity(session: GuardedSession, name: str) -> int:
    return folders.folder_status(session, name, ("UIDVALIDITY",))["UIDVALIDITY"]


def _trash_missing(view: FolderView) -> bool:
    """Matched as ``FolderView.is_trash`` matches it."""
    configured = view.policy.trash_folder
    return configured is not None and not any(
        view.same(entry.display, configured, entry.delimiter) for entry in view.entries.values()
    )


def _classify(view: FolderView, old: str, new: str) -> str:
    was, now = old in view.entries, new in view.entries
    if now and not was and view.selectable(new):
        return "renamed"
    if was and not now and view.selectable(old):
        return "not_renamed"
    return "unknown"


def _unexpected(view: FolderView, plan: RenamePlan) -> bool:
    """A folder at or below either name that is neither approved nor known to the recheck."""
    approved = {ref.name for ref in plan.folders} | {ref.new_name for ref in plan.folders}
    separators = view.known_delimiters() | {plan.delimiter}
    roots = (fold(plan.source), fold(plan.target))
    below = tuple(root + fold(sep) for root in roots for sep in separators)
    for name, entry in view.entries.items():
        if name in approved or name in plan.seen:
            continue
        shown = fold(entry.display)
        if shown in roots or shown.startswith(below):
            return True
    return False


def _kind(states: Sequence[str], ok: bool) -> OutcomeKind:
    """The table of A§2.5.6."""
    found = set(states)
    if "unknown" in found:
        return "unknown"
    if found == {"renamed"}:
        return "done" if ok else "unknown"
    if found == {"not_renamed"}:
        return "unknown" if ok else "not_done"
    return "partial"


class RenameFolder:
    name: Final = "rename_folder"

    def plan(
        self, session: ReadOnlySession, request: Any, policy: WritePolicy, deadline: Deadline
    ) -> RenamePlan:
        assert isinstance(request, RenameRequest)  # noqa: S101
        check_request(request)
        view = folders.load_view(session, policy)
        delimiters = tuple(view.known_delimiters())
        if request.new_parent is not None and request.new_parent.endswith(delimiters):
            raise _refused("new_parent ends with a hierarchy delimiter")
        source = view.find(request.folder)
        delimiter = view.entries[source].delimiter
        if delimiter is None:
            raise _refused("the server gives no hierarchy delimiter for the folder")
        # Else the kept level is empty.
        if source.endswith(delimiters):
            raise _refused("the folder's name ends with a hierarchy delimiter")
        parent = None if request.new_parent is None else view.find(request.new_parent)
        leaf = _leaf(request, source, delimiter)
        _check_leaf(view, leaf)
        if parent is not None:
            target = parent + delimiter + leaf
        elif request.to_top_level:
            target = full_names(view, (leaf,)).levels[-1]
        else:
            above = _above(source, delimiter)
            target = leaf if above is None else above + delimiter + leaf
        # Here, as the engine answers the scope's ``ValueError`` with ``refused``.
        if target == source or target.startswith(source + delimiter):
            raise WriteError("invalid_input", "the new name is the folder itself or below it")
        names = _check_rules(view, request, source, target, delimiter)
        validities = tuple(_uidvalidity(session, name) for name in names)
        listed = _subscribed(session)
        same_parent = _above(source, delimiter) == _above(target, delimiter)
        return RenamePlan(
            policy=policy,
            view=view,
            folders=tuple(
                FolderRef("rename", name, new_name=target + name[len(source) :]) for name in names
            ),
            count=len(names),
            method="in_place" if same_parent else "new_parent",
            notes=(_NOTE, _NO_TRASH_NOTE) if _trash_missing(view) else (_NOTE,),
            request=request,
            source=source,
            target=target,
            delimiter=delimiter,
            prefix=view.personal_prefix(),
            parent=_listed_parent(view, target, delimiter),
            names=names,
            validities=validities,
            subscribed=tuple(name for name in names if name in listed),
        )

    def recheck(self, session: WriteSession, plan: Plan) -> None:
        """STATUS and LSUB go first, so that LIST is as fresh as it can be at the ``RENAME``."""
        assert isinstance(plan, RenamePlan)  # noqa: S101
        validities: dict[str, int] = {}
        failed: dict[str, WriteError] = {}
        for name in plan.names:
            try:
                validities[name] = _uidvalidity(session, name)
            except WriteError as error:
                failed[name] = error
        listed = _subscribed(session)
        view = folders.load_view(session, plan.policy)
        plan.seen.update(view.entries)
        # A folder that is gone shows in the subtree, ahead of its failed STATUS.
        self._compare(view, plan, validities, listed)
        if failed:
            raise next(iter(failed.values()))
        try:
            _check_rules(view, plan.request, plan.source, plan.target, plan.delimiter)
        except WriteError as error:
            # ``invalid_input`` is a proposal's code only (A§2.5.3).
            if error.code == "invalid_input":
                raise _refused(str(error)) from None
            raise

    def _compare(
        self,
        view: FolderView,
        plan: RenamePlan,
        validities: dict[str, int],
        listed: frozenset[str],
    ) -> None:
        """Every bound fact, before any rule."""
        source, delimiter = plan.source, plan.delimiter
        start = source + delimiter
        subtree = {name for name in view.entries if name == source or name.startswith(start)}
        bound = dict(zip(plan.names, plan.validities, strict=True))
        if (
            any(bound[name] != validity for name, validity in validities.items())
            or subtree != set(plan.names)
            or view.entries[source].delimiter != delimiter
            or tuple(name for name in plan.names if name in listed) != plan.subscribed
        ):
            raise _changed()
        try:
            prefix = view.personal_prefix()
        except WriteError:
            raise _changed() from None
        if (
            prefix != plan.prefix
            or _listed_parent(view, plan.target, delimiter) != plan.parent
            or fold(plan.target) in taken_names(view)
            or listed_below(view, plan.target, delimiter)
        ):
            raise _changed()

    def scope(self, plan: Plan) -> WriteScope:
        assert isinstance(plan, RenamePlan)  # noqa: S101
        return WriteScope.rename(plan.source, plan.target, plan.subscribed)

    def apply(self, run: Run, plan: Plan) -> Outcome:
        assert isinstance(plan, RenamePlan)  # noqa: S101
        rename, *subscriptions = run.session.scope.steps
        sent = run.send(rename).status
        unsent = sent == "not_sent"
        states = ["not_renamed" if unsent else "unknown"] * len(plan.folders)
        kind: OutcomeKind = "not_done" if unsent else "unknown"
        notes: list[str] = []
        if not run.lost:
            try:
                view = folders.load_view(run.session, plan.policy)
                found = [_classify(view, ref.name, str(ref.new_name)) for ref in plan.folders]
                unexpected = _unexpected(view, plan)
            except Exception:
                notes.append("read_back_failed")
                kind = "unknown"
            else:
                states, kind = found, _kind(found, sent == "ok")
                if unexpected:
                    kind = "unknown"
                    notes.append("unexpected_folder_listed")
        if kind == "done":
            for step in subscriptions:
                if run.send(step).status == "refused":
                    verb = "subscribe" if step.verb is WriteVerb.SUBSCRIBE else "unsubscribe"
                    notes.append(f"{verb}_failed")
        else:
            notes.append("subscriptions_unchanged")
        return Outcome(
            kind,
            folders=tuple(
                FolderState(ref.name, state, ref.new_name)
                for ref, state in zip(plan.folders, states, strict=True)
            ),
            notes=tuple(dict.fromkeys(notes)),
        )


OPERATION: Final = RenameFolder()
