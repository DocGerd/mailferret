"""The ``delete_folder`` operation (A§2.5.6, T-34): empty folders only."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Final

from mailferret.imap import GuardedSession, ReadOnlySession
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

STUB: Final = False

_ITEMS: Final = ("MESSAGES", "UIDNEXT", "UIDVALIDITY")
_HAS_CHILDREN: Final = "\\haschildren"
_NOTE: Final = "mail_delivered_during_delete_is_lost"
_WARNING: Final = (
    "IMAP cannot delete a folder only if it is still empty: mail that arrives between the last "
    "check and the deletion is lost with the folder. Do not delete a folder that a mail filter "
    "delivers into."
)


@dataclass(frozen=True, kw_only=True)
class DeletePlan(Plan):
    uidnext: int


def _fold_inbox(name: str, delimiters: set[str]) -> str:
    """A leading ``INBOX`` in upper case; with no ``delimiters``, whatever follows it."""
    head, tail = name[:5], name[5:]
    whole = not tail or not delimiters or tail.startswith(tuple(delimiters))
    return "INBOX" + tail if whole and head.isascii() and head.upper() == "INBOX" else name


def _has_children(view: FolderView, name: str) -> bool:
    """Any sign is enough. Without a delimiter to go by, any longer name counts."""
    entry = view.entries[name]
    if _HAS_CHILDREN in entry.attributes:
        return True
    delimiters = {e.delimiter for e in view.entries.values() if e.delimiter}
    delimiters |= {s.delimiter for s in view.namespaces or () if s.delimiter}
    if name.endswith(tuple(delimiters)):
        return True
    prefixes: tuple[str, ...]
    boundaries: set[str] = set()
    if not entry.delimiter or not delimiters:
        prefixes = (name,)
    else:
        prefixes = tuple(name + delimiter for delimiter in delimiters)
        boundaries = delimiters
    folded = tuple(_fold_inbox(prefix, boundaries) for prefix in prefixes)
    return any(
        other != name
        and (other.startswith(prefixes) or _fold_inbox(other, boundaries).startswith(folded))
        for other in view.entries
    )


def _status(session: GuardedSession, name: str) -> dict[str, int]:
    return folders.folder_status(session, name, _ITEMS)


class DeleteFolder:
    """``request``: the folder as ``list_folders`` shows it."""

    name: Final = "delete_folder"

    def plan(
        self, session: ReadOnlySession, request: Any, policy: WritePolicy, deadline: Deadline
    ) -> DeletePlan:
        view = folders.load_view(session, policy)
        name = view.find(request)
        view.check(name, "delete", self.name)
        if _has_children(view, name):
            raise WriteError("refused", "the folder has folders below it")
        status = _status(session, name)
        if status["MESSAGES"]:
            raise WriteError("refused", "the folder is not empty")
        return DeletePlan(
            policy=policy,
            view=view,
            folders=(FolderRef("delete", name),),
            count=0,
            uidvalidity=status["UIDVALIDITY"],
            uidnext=status["UIDNEXT"],
            facts={"message_count": 0, "warning": _WARNING},
            notes=(_NOTE,),
        )

    def recheck(self, session: WriteSession, plan: Plan) -> None:
        """The STATUS is the last command before ``DELETE`` (T-34)."""
        assert isinstance(plan, DeletePlan)  # noqa: S101
        changed = WriteError("state_changed", "the mailbox changed since the proposal")
        view = folders.load_view(session, plan.policy)
        name = plan.folders[0].name
        try:
            status = _status(session, name)
        except WriteError:
            # A vanished folder has no status either.
            if name not in view.entries:
                raise changed from None
            raise
        if (
            name not in view.entries
            or status["UIDVALIDITY"] != plan.uidvalidity
            or status["UIDNEXT"] != plan.uidnext
            or status["MESSAGES"]
            or _has_children(view, name)
        ):
            raise changed
        view.check(name, "delete", self.name)

    def scope(self, plan: Plan) -> WriteScope:
        return WriteScope.delete(plan.folders[0].name)

    def apply(self, run: Run, plan: Plan) -> Outcome:
        name = plan.folders[0].name
        sent = {step.verb: run.send(step).status for step in run.session.scope.steps}
        deleted = sent[WriteVerb.DELETE] == "ok"
        notes: tuple[str, ...] = ()
        if deleted and sent[WriteVerb.UNSUBSCRIBE] != "ok":
            notes = ("unsubscribe_failed",)
        listed: bool | None = None
        if not run.lost:
            try:
                listed = name in folders.load_view(run.session, plan.policy).entries
            except Exception:
                notes += ("read_back_failed",)
        kind: OutcomeKind
        if listed is None:
            state = "unknown"
            kind = "not_done" if sent[WriteVerb.DELETE] in ("refused", "not_sent") else "unknown"
        elif listed:
            state = "present"
            # An OK that the listing contradicts is not a result anyone can rely on.
            kind = "unknown" if deleted else "not_done"
            if deleted:
                notes += ("folder_still_listed",)
        else:
            state = "deleted" if deleted else "not_listed"
            kind = "done" if deleted else "not_done"
        return Outcome(kind, folders=(FolderState(name, state),), notes=notes)


OPERATION: Final = DeleteFolder()
