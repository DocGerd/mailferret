"""The ``move`` operation (A§2.5.6), and the seam ``trash`` builds on.

``MoveOperation(name, resolve)``: ``resolve(view, request)`` gives the target's server name and
extra preview facts. It runs at plan and again at recheck; another answer is ``state_changed``.
``name`` goes into the folder matrix.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Final

from mailferret.approval import JsonObject
from mailferret.imap import (
    Capabilities,
    CommandRejected,
    GuardedSession,
    ReadOnlySession,
    SessionError,
)
from mailferret.imap.write_grammar import WriteScope
from mailferret.imap.write_session import WriteSession
from mailferret.query.deadline import Deadline
from mailferret.query.search import summaries
from mailferret.write.api import (
    FolderRef,
    MessageState,
    MessageStateKind,
    Outcome,
    OutcomeKind,
    Plan,
    PreviewMessage,
    Run,
    Sent,
    WriteError,
    WritePolicy,
)
from mailferret.write.folders import FolderView, folder_status, load_view


@dataclass(frozen=True)
class MoveRequest:
    """``source`` and ``target`` are folders as displayed; ``trash`` sends no ``target``."""

    source: str
    uidvalidity: int
    uids: tuple[int, ...]
    target: str | None = None


Resolver = Callable[[FolderView, MoveRequest], tuple[str, JsonObject]]


@dataclass(frozen=True, kw_only=True)
class MovePlan(Plan):
    request: MoveRequest
    target_uidvalidity: int


def _refused(message: str) -> WriteError:
    return WriteError("refused", message)


def _changed() -> WriteError:
    return WriteError("state_changed", "the mailbox changed since the proposal")


def _method(capabilities: Capabilities) -> str | None:
    if capabilities.move:
        return "move"
    return "copy_delete" if capabilities.uidplus else None


def _present(session: GuardedSession, uids: tuple[int, ...]) -> frozenset[int]:
    """Which of ``uids`` the selected folder holds; servers skip a missing one silently."""
    found = session.search(["UID", ",".join(map(str, uids))])
    return frozenset(found) & frozenset(uids)


def _validity(session: GuardedSession, name: str) -> int:
    return folder_status(session, name, ["UIDVALIDITY"])["UIDVALIDITY"]


@contextmanager
def _holding(held: list[WriteError]) -> Iterator[None]:
    try:
        yield
    except WriteError as error:
        if error.code != "refused":
            raise
        held.append(error)
    except SessionError:
        if not held:
            raise


_NOT_SENT: Final = Sent("not_sent")


def _state(
    method: str,
    uid: int,
    first: Sent,
    store: Sent,
    expunge: Sent,
    left: frozenset[int] | None,
) -> MessageStateKind:
    """What the server's answers show of one message; ``left`` None: no read-back.

    ``first`` is the ``MOVE`` or ``COPY``. ``copied`` needs the ``COPYUID`` to name the message,
    or an OK ``COPY`` without any ``COPYUID`` and the read-back still showing it. ``moved`` needs
    the message gone, or the OK of the command that removes it; ``in_source`` needs the read-back.
    """
    ok = first.status == "ok"
    named = first.copied is not None and uid in first.copied
    marked = store.status == "ok" and expunge.status != "ok"
    if left is not None:
        if uid in left:
            if named:
                return "copied_marked_deleted" if marked else "copied"
            # A COPY skips a missing UID silently, but this one is there.
            return "copied" if method != "move" and ok and first.copied is None else "in_source"
        if method == "move":
            if named:
                return "moved"
            # Without a COPYUID, the OK is what says where the message went.
            return "moved" if ok and first.copied is None else "unknown"
        return "moved" if ok and named else "unknown"
    if method == "move":
        return "moved" if ok and (named or first.copied is None) else "unknown"
    if not (ok and named) or expunge.status in ("refused", "unknown"):
        return "unknown"
    # Here the EXPUNGE got an OK, or was never sent: after a STORE OK too, if the guard refused it.
    if expunge.status == "ok":
        return "moved"
    return "copied_marked_deleted" if marked else "copied"


def _kind(states: set[MessageStateKind], all_ok: bool) -> OutcomeKind:
    if states == {"moved"}:
        # The engine reads "done" with no OK as "not done".
        return "done" if all_ok else "partial"
    if states == {"in_source"}:
        return "not_done"
    if "unknown" in states and states <= {"unknown", "in_source"}:
        return "unknown"
    return "partial"


class MoveOperation:
    def __init__(self, name: str, resolve: Resolver) -> None:
        self.name = name
        self._resolve = resolve

    def plan(
        self,
        session: ReadOnlySession,
        request: MoveRequest,
        policy: WritePolicy,
        deadline: Deadline,
    ) -> MovePlan:
        uids = request.uids
        if len(uids) > policy.max_messages:
            raise WriteError("limit_exceeded", "too many messages", "L-94")
        if not uids or len(set(uids)) != len(uids):
            raise WriteError("invalid_input", "name each message once")
        view = load_view(session, policy)
        source = view.find(request.source)
        target, facts = self._resolve(view, request)
        if source == target:
            raise WriteError("invalid_input", "the target is the source folder")
        view.check(source, "source", self.name)
        view.check(target, "target", self.name)
        method = _method(session.capabilities)
        if method is None:
            raise _refused("the server has neither MOVE nor UIDPLUS")
        target_uidvalidity = _validity(session, target)
        uidvalidity = session.examine(source).get(b"UIDVALIDITY")
        if type(uidvalidity) is not int:
            raise _refused("the source folder has no UIDVALIDITY")
        if uidvalidity != request.uidvalidity:
            raise WriteError("invalid_input", "the refs are out of date; search again")
        if _present(session, uids) != frozenset(uids):
            raise WriteError("not_found", "a message is no longer in the folder")
        hits, _ = summaries(session, list(uids), policy.limits, deadline)
        return MovePlan(
            policy=policy,
            view=view,
            folders=(FolderRef("source", source), FolderRef("target", target)),
            count=len(uids),
            uids=uids,
            uidvalidity=uidvalidity,
            method=method,
            facts=facts,
            messages=tuple(
                PreviewMessage(
                    hit.uid,
                    hit.internal_date.isoformat() if hit.internal_date else None,
                    hit.size,
                    hit.subject,
                    ", ".join(hit.sender),
                )
                for hit in hits
            ),
            notes=() if all(hit.readable for hit in hits) else ("message_unreadable",),
            request=request,
            target_uidvalidity=target_uidvalidity,
        )

    def recheck(self, session: WriteSession, plan: MovePlan) -> None:
        view = load_view(session, plan.policy)
        source, target = (folder.name for folder in plan.folders)
        if source not in view.entries or target not in view.entries:
            raise _changed()
        # A refusal waits until every bound fact that can be read is compared.
        held: list[WriteError] = []
        with _holding(held):
            if self._resolve(view, plan.request) != (target, plan.facts):
                raise _changed()
        with _holding(held):
            if _validity(session, target) != plan.target_uidvalidity:
                raise _changed()
        if _method(session.capabilities) != plan.method:
            raise _changed()
        with _holding(held):
            try:
                selected = session.select_source()
            except CommandRejected:
                raise _refused("the source folder cannot be selected") from None
            # A READ-ONLY answer has no UIDVALIDITY, so this comes before the comparison.
            if not selected.writable:
                raise _refused("the source folder is read-only")
            if selected.uidvalidity != plan.uidvalidity or _present(session, plan.uids) != (
                frozenset(plan.uids)
            ):
                raise _changed()
        if held:
            raise held[0]
        view.check(source, "source", self.name)
        view.check(target, "target", self.name)

    def scope(self, plan: MovePlan) -> WriteScope:
        source, target = (folder.name for folder in plan.folders)
        make = WriteScope.move if plan.method == "move" else WriteScope.copy_delete
        return make(source, target, plan.uids, target_uidvalidity=plan.target_uidvalidity)

    def apply(self, run: Run, plan: MovePlan) -> Outcome:
        """Never raises after a send: the engine would answer without any message state."""
        method = plan.method or ""
        steps = run.session.scope.steps
        notes: list[str] = []
        first = run.send(steps[0])
        store = expunge = _NOT_SENT
        sent = [first]
        if method == "copy_delete" and first.status == "ok":
            # STORE without every copy named is refused by the guard, which ends the session.
            if first.copied is not None and set(first.copied) == set(plan.uids):
                store = run.send(steps[1])
                if store.status == "ok":
                    expunge = run.send(steps[2])
                elif store.status in ("refused", "unknown"):
                    notes.append("flag_state_unknown")
            else:
                notes.append("copy_not_confirmed")
        if method == "copy_delete":
            sent += [store, expunge]
        left: frozenset[int] | None = None
        if not run.lost:
            try:
                left = _present(run.session, plan.uids)
            except Exception:
                notes.append("read_back_failed")
        # An OK EXPUNGE leaves only what no longer carries \Deleted.
        if expunge.status == "ok" and left:
            notes.append("flag_state_unknown")
        target = plan.folders[1].name
        messages: list[MessageState] = []
        for uid in plan.uids:
            state = _state(method, uid, first, store, expunge, left)
            new_uid = None if first.copied is None else first.copied.get(uid)
            messages.append(
                MessageState(uid, state)
                if new_uid is None
                else MessageState(uid, state, target, plan.target_uidvalidity, new_uid)
            )
        states = {m.state for m in messages}
        kind: OutcomeKind = "unknown"
        if first.status == "not_sent":
            kind = "not_done"
        elif left is not None:
            kind = _kind(states, all(s.status == "ok" for s in sent))
        elif states <= {"copied", "copied_marked_deleted"}:
            # The answers alone show a copy and no removal.
            kind = "partial"
        return Outcome(kind, tuple(messages), notes=tuple(notes))


def _by_name(view: FolderView, request: MoveRequest) -> tuple[str, JsonObject]:
    if request.target is None:
        raise WriteError("invalid_input", "no target folder")
    return view.find(request.target), {}


STUB: Final = False
OPERATION: Final = MoveOperation("move", _by_name)
