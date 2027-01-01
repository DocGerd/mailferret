"""Open proposals, the rate limits and the commit sequence (A§2.5.4, A§2.5.5)."""

from __future__ import annotations

import contextlib
import math
import re
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any, Final, Literal, Protocol

from mailferret.approval import (
    ApprovalError,
    ApprovalStore,
    AuditLog,
    AuditRecord,
    JsonObject,
    JsonValue,
    Proposal,
    decision_binds,
    is_valid_id,
    new_id,
)
from mailferret.imap import ConnectHandle, DeadlineExceeded
from mailferret.imap.write_grammar import WriteScope, WriteVerb, wire_name
from mailferret.imap.write_session import WriteSession
from mailferret.limits import (
    MAX_CREATE_FOLDER_LEVELS,
    MAX_FOLDER_NAME_BYTES,
    MAX_OPEN_PROPOSALS,
    MAX_PREVIEW_FIELD_CHARS,
    MAX_PROPOSALS_PER_MINUTE,
    PROPOSAL_LIFETIME_SECONDS,
    PROPOSAL_SET_BACK_SECONDS,
)
from mailferret.query.deadline import Deadline
from mailferret.query.errors import QueryError
from mailferret.query.folders import display_name
from mailferret.write import create_folder, delete_folder, move, rename_folder, trash
from mailferret.write.api import (
    MAX_DOCUMENT_DEPTH,
    SUBSCRIPTION_VERBS,
    Connector,
    FolderRef,
    Operation,
    Outcome,
    OutcomeKind,
    Plan,
    PreviewMessage,
    Read,
    Run,
    StepReport,
    WriteError,
    WritePolicy,
)
from mailferret.write.folders import FolderView

OPERATIONS: Final[Mapping[str, Operation[Any]]] = {
    operation.name: operation
    for operation in (
        move.OPERATION,
        trash.OPERATION,
        create_folder.OPERATION,
        delete_folder.OPERATION,
        rename_folder.OPERATION,
    )
}

DECISION_ATTEMPTS: Final = 5
_DECISION_PAUSE_SECONDS: Final = 0.05
_KEY: Final = re.compile(r"[a-z][a-z0-9_]{0,31}")
_TOKEN: Final = re.compile(r"[a-z0-9][a-z0-9_.-]{0,63}")
_CONTROL: Final = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")
_RESERVED: Final = frozenset({"messages", "notes", "method", "uidvalidity"})
# A verb that is not listed goes with no method.
_METHODS: Final = {WriteVerb.MOVE: "move", WriteVerb.COPY: "copy_delete"}
_ROLES: Final = {
    "move": {"source", "target"},
    "trash": {"source", "target"},
    "create_folder": {"create"},
    "delete_folder": {"delete"},
    "rename_folder": {"rename"},
}

Decision = Literal["approved", "declined", "mismatch", "pending"]


class Timer(Protocol):
    def start(self) -> None: ...

    def cancel(self) -> None: ...


TimerFactory = Callable[[float, Callable[[], None]], Timer]


def _daemon_timer(interval: float, function: Callable[[], None]) -> Timer:
    timer = threading.Timer(interval, function)
    timer.daemon = True
    return timer


class Approver(Protocol):
    def decision(self, proposal_id: str, sha256: str) -> Decision: ...


class StoreApprover:
    """The decision file of ``mailferret approve``: the only approver."""

    def __init__(self, store: ApprovalStore) -> None:
        self._store = store

    def decision(self, proposal_id: str, sha256: str) -> Decision:
        """``ApprovalError`` for a file that cannot be read."""
        attempt = 1
        while True:
            try:
                stored = self._store.read_decision(proposal_id)
                break
            except ApprovalError as error:
                # Windows answers so while the file is being replaced.
                if error.reason not in ("io", "not_regular") or attempt >= DECISION_ATTEMPTS:
                    raise
                attempt += 1
                time.sleep(_DECISION_PAUSE_SECONDS)
        if stored is None:
            return "pending"
        if not decision_binds(stored.decision, sha256):
            return "mismatch"
        return "approved" if stored.decision.decision == "approved" else "declined"


@dataclass(frozen=True)
class Proposed:
    """What ``server/`` shows of a new proposal; the message strings are cleaned and cut."""

    proposal_id: str
    operation: str
    account: str
    expires_in_seconds: int
    folders: tuple[FolderRef, ...]
    count: int
    method: str | None
    uidvalidity: int | None
    facts: JsonObject
    messages: tuple[PreviewMessage, ...]
    notes: tuple[str, ...]


@dataclass(frozen=True)
class CommitResult:
    proposal_id: str
    operation: str
    account: str
    outcome: Outcome


@dataclass(frozen=True)
class _Open:
    id: str
    account: str
    operation: Operation[Any]
    plan: Plan
    scope: WriteScope
    sha256: str
    created: float
    expires: float
    deadline: float

    def record(
        self,
        event: Literal["proposed", "expired", "approved", "declined", "started", "result"],
        *,
        outcome: str | None = None,
        steps: tuple[str, ...] = (),
        error_code: str | None = None,
    ) -> AuditRecord:
        plan = self.plan
        return AuditRecord(
            event,
            self.id,
            self.account,
            self.operation.name,
            folders=tuple(folder.name for folder in plan.folders),
            uidvalidity=plan.uidvalidity,
            uids=plan.uids,
            count=plan.count,
            method=plan.method,
            special_use=next((f.special_use for f in plan.folders if f.special_use), None),
            target=plan.folders[0].new_name if self.operation.name == "rename_folder" else None,
            outcome=outcome,
            steps=steps,
            error_code=error_code,
        )


class _Connection:
    """The one connection of a commit and its `L-13` expiry."""

    def __init__(self) -> None:
        self.handle = ConnectHandle()
        self.session: WriteSession | None = None
        self.expired = False
        self._lock = threading.Lock()

    def expire(self) -> None:
        with self._lock:
            self.expired = True
            session = self.session
        if session is not None:
            session.expire()
        self.handle.shutdown()

    def publish(self, session: WriteSession) -> None:
        with self._lock:
            self.session = session
            if self.expired:
                raise DeadlineExceeded
        self.handle.release()

    def end(self) -> None:
        """LOGOUT on a usable session, never CLOSE; safe to call twice."""
        session = self.session
        if session is None:
            return
        try:
            if session.usable:
                session.logout()
        except Exception:  # noqa: S110 - the commit's answer is already decided
            pass
        finally:
            session.close()


def _check_names(folders: tuple[FolderRef, ...]) -> None:
    """Before any audit record, which raises on an over-long name."""
    names: list[str | None] = [folder.name for folder in folders]
    names += [f.new_name for f in folders if f.role == "rename" or f.new_name is not None]
    for name in names:
        if type(name) is not str or not name:
            raise WriteError("refused", "the plan names no folder")
        if len(name.encode("utf-8", "surrogatepass")) > MAX_FOLDER_NAME_BYTES:
            raise WriteError("limit_exceeded", "a folder name is too long", "L-41")
        try:
            wire = wire_name(name)
        except ValueError:
            raise WriteError("refused", "a folder name cannot be sent") from None
        if len(wire) > MAX_FOLDER_NAME_BYTES:
            raise WriteError("limit_exceeded", "a folder name is too long", "L-41")


def _check_plan(name: str, plan: Plan, scope: WriteScope) -> None:
    """The scope sends nothing the document does not show."""
    mismatch = WriteError("refused", "the plan and its commands do not match")
    if type(scope) is not WriteScope:
        raise mismatch
    named: dict[str, list[str | None]] = {}
    for folder in plan.folders:
        if folder.special_use is not None and name != "create_folder":
            raise mismatch
        if folder.new_name is not None and folder.role != "rename":
            raise mismatch
        named.setdefault(folder.role, []).append(folder.name)
    if set(named) != _ROLES.get(name):
        raise mismatch
    first = scope.steps[0]
    if name == "rename_folder":
        if not _rename_matches(plan, scope):
            raise mismatch
        return
    if plan.method != _METHODS.get(first.verb):
        raise mismatch
    uids = plan.uids
    if name in ("move", "trash"):
        if first.verb not in (WriteVerb.MOVE, WriteVerb.COPY):
            raise mismatch
        if named["source"] != [scope.source] or named["target"] != [first.name]:
            raise mismatch
        if sorted(first.uids) != sorted(uids) or plan.count != len(uids):
            raise mismatch
        if sorted(message.uid for message in plan.messages) != sorted(uids):
            raise mismatch
        return
    if uids or plan.messages:
        raise mismatch
    if name == "create_folder":
        levels = [(s.name, s.use) for s in scope.steps if s.verb is WriteVerb.CREATE]
        documented = [(f.name, f.special_use) for f in plan.folders]
        if first.verb is not WriteVerb.CREATE or levels != documented:
            raise mismatch
        if plan.count != len(levels):
            raise mismatch
    elif first.verb is not WriteVerb.DELETE or named["delete"] != [first.name] or plan.count:
        raise mismatch


def _rename_matches(plan: Plan, scope: WriteScope) -> bool:
    """The whole subtree of the first folder, moved as one, and nothing else."""
    first = scope.steps[0]
    old = [folder.name for folder in plan.folders]
    new = [folder.new_name or "" for folder in plan.folders]
    source, target = old[0], new[0]
    if first.verb is not WriteVerb.RENAME or (first.name, first.new_name) != (source, target):
        return False
    if plan.uids or plan.messages or plan.uidvalidity is not None or plan.count != len(old):
        return False
    entry = plan.view.entries.get(source)
    if entry is None or not entry.delimiter:
        return False
    delimiter = entry.delimiter
    start = source + delimiter
    subtree = {source, *(name for name in plan.view.entries if name.startswith(start))}
    if len(set(old)) != len(old) or set(old) != subtree:
        return False
    if target.startswith(start) or len(set(new)) != len(new):
        return False
    if any(b != target + a[len(source) :] or a == b for a, b in zip(old, new, strict=True)):
        return False
    same_parent = source.rpartition(delimiter)[0] == target.rpartition(delimiter)[0]
    if plan.method != ("in_place" if same_parent else "new_parent"):
        return False
    # The guard compares prefixes only: ``Work2`` beside ``Work`` would pass it.
    unsubscribed = (s.name for s in scope.steps if s.verb is WriteVerb.UNSUBSCRIBE)
    return all(name in subtree for name in unsubscribed)


def _unshowable() -> WriteError:
    return WriteError("refused", "the preview cannot be shown")


def _check_json(value: object, depth: int) -> None:
    """``depth`` counts the containers around ``value``."""
    if value is None or type(value) in (bool, int, str):
        return
    if type(value) is float and math.isfinite(value):
        return
    if depth >= MAX_DOCUMENT_DEPTH:
        raise _unshowable()
    if type(value) is list:
        for item in value:
            _check_json(item, depth + 1)
    elif type(value) is dict:
        for key, item in value.items():
            if type(key) is not str or _KEY.fullmatch(key) is None:
                raise _unshowable()
            _check_json(item, depth + 1)
    else:
        raise _unshowable()


def _clean(text: str | None) -> str:
    if text is None:
        return ""
    shown = _CONTROL.sub(" ", display_name(text)[0])
    if len(shown) > MAX_PREVIEW_FIELD_CHARS:
        shown = shown[: MAX_PREVIEW_FIELD_CHARS - 1] + "\u2026"
    return shown


def _cleaned(message: PreviewMessage) -> PreviewMessage:
    if type(message.uid) is not int:
        raise _unshowable()
    size = message.size
    return PreviewMessage(
        message.uid,
        _clean(message.date),
        size if type(size) is int and size >= 0 else None,
        _clean(message.subject),
        _clean(message.sender),
    )


def _documents(
    plan: Plan, messages: tuple[PreviewMessage, ...], notes: tuple[str, ...]
) -> tuple[JsonObject, JsonObject]:
    """``(targets, preview)`` in the shape ``mailferret approve`` requires (see ``api``)."""
    if type(plan.count) is not int or plan.count < 0:
        raise _unshowable()
    if type(plan.facts) is not dict or _RESERVED & plan.facts.keys():
        raise _unshowable()
    folders: list[JsonValue] = []
    for f in plan.folders:
        entry: JsonObject = {"role": f.role, "name": f.name}
        if f.special_use is not None:
            entry["special_use"] = f.special_use
        if f.new_name is not None:
            entry["new_name"] = f.new_name
        folders.append(entry)
    if not folders:
        raise _unshowable()
    preview: JsonObject = dict(plan.facts)
    preview["messages"] = [
        {
            "uid": m.uid,
            "date": m.date,
            "size": m.size,
            "subject": m.subject,
            "sender": m.sender,
        }
        for m in messages
    ]
    preview["notes"] = list(notes)
    if plan.method is not None:
        preview["method"] = plan.method
    if plan.uidvalidity is not None:
        preview["uidvalidity"] = plan.uidvalidity
    _check_json(preview, 0)
    return {"folders": folders, "count": plan.count}, preview


def _step_token(step: StepReport) -> str:
    token = f"{WriteVerb(step.command).name.lower()}.{step.status}"
    return f"{token}.{step.server_code.lower()}" if step.server_code else token


def _settle(outcome: Outcome, run: Run, scope: WriteScope) -> Outcome:
    """Correct an outcome the steps do not support."""
    kind: OutcomeKind = outcome.outcome
    if kind not in ("done", "partial", "not_done", "unknown"):
        raise ValueError("not an outcome")
    steps = run.steps
    if any(step.status == "unknown" for step in steps):
        kind = "unknown"
    else:
        required = [step for step in scope.steps if step.verb not in SUBSCRIPTION_VERBS]
        succeeded = [step for step in required if step in run.succeeded]
        if kind == "done" and (run.guard_refused or succeeded != required):
            kind = "partial" if succeeded else "not_done"
        elif kind == "not_done" and succeeded:
            kind = "partial"
    notes = outcome.notes + (("command_not_sent",) if run.guard_refused else ())
    return replace(outcome, outcome=kind, steps=steps, notes=notes)


def _invalid() -> WriteError:
    return WriteError("proposal_invalid", "the proposal cannot be used")


def _timeout() -> WriteError:
    return WriteError("timeout", "the tool deadline passed")


class Engine:
    """One per server process; ``commit`` and ``propose`` may run on several threads.

    ``clock`` (monotonic) and ``wall`` both bound a proposal; whichever ends first counts.
    """

    def __init__(
        self,
        accounts: Mapping[str, tuple[WritePolicy, Connector]],
        store: ApprovalStore,
        audit: AuditLog,
        *,
        operations: Mapping[str, Operation[Any]] = OPERATIONS,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
        timer_factory: TimerFactory = _daemon_timer,
    ) -> None:
        if any(policy.account != account for account, (policy, _) in accounts.items()):
            raise ValueError("a policy under another account's id")
        self._accounts = dict(accounts)
        self._store = store
        self._audit = audit
        self._approver: Approver = StoreApprover(store)
        self._operations = dict(operations)
        self._clock = clock
        self._wall = wall
        self._timer_factory = timer_factory
        self._lock = threading.Lock()
        self._open: dict[str, _Open] = {}
        self._pending = 0
        self._recent: list[float] = []
        self._slots = {account: threading.Lock() for account in accounts}

    def close(self) -> None:
        self._expire()
        self._audit.close()

    # -- propose ---------------------------------------------------------------------------

    def propose(
        self,
        account: str,
        operation: str,
        request: object,
        *,
        read: Read[Plan],
        deadline: Deadline,
    ) -> Proposed:
        """Open a proposal; ``QueryError`` and session errors of the plan pass through."""
        self._expire()
        entry = self._accounts.get(account)
        found = self._operations.get(operation)
        if (
            entry is None
            or found is None
            or found.name != operation
            or operation not in entry[0].operations
        ):
            raise WriteError("refused", "the operation is not enabled for this account")
        policy = entry[0]
        reserved = self._reserve()
        registered = False
        try:
            plan = read(lambda session: found.plan(session, request, policy, deadline))
            proposed = self._register(account, found, policy, plan)
            registered = True
            return proposed
        finally:
            if not registered:
                self._unreserve(reserved)

    def _reserve(self) -> float:
        with self._lock:
            now = self._clock()
            self._recent = [at for at in self._recent if now - at < 60]
            if len(self._recent) >= MAX_PROPOSALS_PER_MINUTE:
                raise WriteError("limit_exceeded", "too many proposals in a minute", "L-96")
            if len(self._open) + self._pending >= MAX_OPEN_PROPOSALS:
                raise WriteError("limit_exceeded", "too many open proposals", "L-97")
            self._recent.append(now)
            self._pending += 1
            return now

    def _unreserve(self, reserved: float) -> None:
        with self._lock:
            self._pending -= 1
            if reserved in self._recent:
                self._recent.remove(reserved)

    def _register(
        self, account: str, operation: Operation[Any], policy: WritePolicy, plan: Plan
    ) -> Proposed:
        if (
            not isinstance(plan, Plan)
            or not isinstance(plan.view, FolderView)
            or plan.policy != policy
            or plan.view.policy != policy
        ):
            raise WriteError("refused", "the plan was not made under this policy")
        if len(plan.uids) > policy.max_messages:
            raise WriteError("limit_exceeded", "too many messages", "L-94")
        if sum(folder.role == "create" for folder in plan.folders) > MAX_CREATE_FOLDER_LEVELS:
            raise WriteError("limit_exceeded", "too many folder levels", "L-100")
        if sum(folder.role == "rename" for folder in plan.folders) > policy.max_rename_folders:
            raise WriteError("limit_exceeded", "too many folders would be renamed", "L-104")
        _check_names(plan.folders)
        try:
            scope = operation.scope(plan)
        except ValueError:
            raise WriteError("refused", "the plan has no valid commands") from None
        _check_plan(operation.name, plan, scope)
        messages = tuple(_cleaned(message) for message in plan.messages)
        notes = tuple(dict.fromkeys(plan.notes + plan.view.notes))
        targets, preview = _documents(plan, messages, notes)
        # Best effort: a directory that cannot be used fails the write below.
        with contextlib.suppress(ApprovalError):
            self._store.sweep()
        created = datetime.fromtimestamp(int(self._wall()), UTC)
        expires = created + timedelta(seconds=PROPOSAL_LIFETIME_SECONDS)
        try:
            proposal = Proposal(
                new_id(), operation.name, account, created, expires, targets, preview
            )
            sha256 = self._store.write_proposal(proposal)
        except ApprovalError as error:
            if error.reason == "too_large":
                raise WriteError("limit_exceeded", "the preview is too large", "L-98") from None
            raise WriteError("refused", "the proposal cannot be written") from None
        opened = _Open(
            proposal.id,
            account,
            operation,
            plan,
            scope,
            sha256,
            created.timestamp(),
            expires.timestamp(),
            self._clock() + PROPOSAL_LIFETIME_SECONDS,
        )
        audited = False
        try:
            self._audit.append(opened.record("proposed"))
            audited = True
        except ApprovalError:
            raise WriteError("refused", "the audit log cannot be written") from None
        finally:
            if not audited:
                self._delete(proposal.id)
        with self._lock:
            self._pending -= 1
            self._open[opened.id] = opened
        return Proposed(
            proposal.id,
            operation.name,
            account,
            PROPOSAL_LIFETIME_SECONDS,
            plan.folders,
            plan.count,
            plan.method,
            plan.uidvalidity,
            plan.facts,
            messages,
            notes,
        )

    # -- proposals -------------------------------------------------------------------------

    def _delete(self, proposal_id: str) -> None:
        with contextlib.suppress(ApprovalError):
            self._store.delete(proposal_id)

    def _note(self, opened: _Open, event: Literal["declined", "expired", "approved"]) -> None:
        """A line about a proposal that sends nothing; its failure changes no answer."""
        with contextlib.suppress(ApprovalError):
            self._audit.append(opened.record(event))

    def _ended(self, opened: _Open) -> bool:
        now = self._wall()
        return (
            self._clock() >= opened.deadline
            or now >= opened.expires
            or now < opened.created - PROPOSAL_SET_BACK_SECONDS
        )

    def _expire(self) -> None:
        with self._lock:
            ended = [opened for opened in self._open.values() if self._ended(opened)]
            for opened in ended:
                del self._open[opened.id]
        for opened in ended:
            try:
                decision = self._approver.decision(opened.id, opened.sha256)
            except ApprovalError:
                decision = "pending"
            if decision == "approved" or decision == "declined":
                self._note(opened, decision)
            self._note(opened, "expired")
            self._delete(opened.id)

    def _take(self, proposal_id: str) -> _Open:
        """Remove the proposal: of concurrent callers exactly one gets it."""
        with self._lock:
            opened = self._open.get(proposal_id)
            if opened is None or self._ended(opened):
                raise _invalid()
            return self._open.pop(proposal_id)

    # -- commit ----------------------------------------------------------------------------

    def commit(
        self, proposal_id: str, *, remaining: Callable[[], float] | None = None
    ) -> CommitResult:
        """Carry out an approved proposal once.

        ``WriteError``, connection and login errors: no write command was sent. ``remaining`` is
        the seconds an earlier clock (the server's) has left of `L-13`.
        """
        start, started = self._clock(), self._wall()
        if not is_valid_id(proposal_id):
            raise _invalid()
        self._expire()
        with self._lock:
            opened = self._open.get(proposal_id)
        if opened is None:
            raise _invalid()
        policy, connector = self._accounts[opened.account]
        budget = policy.limits.tool_deadline_seconds if remaining is None else remaining()
        if budget <= 0:
            raise _timeout()
        try:
            decision = self._approver.decision(proposal_id, opened.sha256)
        except ApprovalError:
            raise WriteError("refused", "the decision cannot be read") from None
        if decision == "pending":
            raise WriteError("approval_required", "nobody has decided on the proposal")
        if decision != "approved":
            self._take(proposal_id)
            self._delete(proposal_id)
            if decision == "declined":
                self._note(opened, "declined")
            raise _invalid()
        slot = self._slots[opened.account]
        if not slot.acquire(blocking=False):
            raise WriteError("timeout", "another commit of this account is running")
        try:
            self._take(proposal_id)
            self._delete(proposal_id)
            try:
                self._audit.append(opened.record("approved"))
                self._audit.append(opened.record("started"))
            except ApprovalError:
                raise WriteError("refused", "the audit log cannot be written") from None
            outcome = self._carry_out(opened, connector, start + budget, started)
            return CommitResult(proposal_id, opened.operation.name, opened.account, outcome)
        finally:
            slot.release()

    def _carry_out(
        self, opened: _Open, connector: Connector, deadline: float, started: float
    ) -> Outcome:
        connection = _Connection()
        timer: Timer | None = None
        try:
            try:
                left = deadline - self._clock()
                if left <= 0:
                    raise DeadlineExceeded
                timer = self._timer_factory(left, connection.expire)
                timer.start()
                session = self._recheck(opened, connector, connection, deadline, started)
                session.begin_write()
            except BaseException as error:
                # Nothing was sent: the error is the answer.
                lapsed = connection.expired or isinstance(error, DeadlineExceeded)
                if lapsed and isinstance(error, Exception):
                    self._result(opened, "not_done", error_code="timeout")
                    raise _timeout() from None
                code = getattr(error, "code", None)
                if not (isinstance(code, str) and _TOKEN.fullmatch(code)):
                    code = "error"
                self._result(opened, "not_done", error_code=code)
                raise
            return self._apply(opened, connection, session)
        finally:
            connection.end()
            connection.handle.release()
            if timer is not None:
                timer.cancel()

    def _recheck(
        self,
        opened: _Open,
        connector: Connector,
        connection: _Connection,
        deadline: float,
        started: float,
    ) -> WriteSession:
        session = connector.connect(
            opened.scope, connection.handle, deadline=deadline, started=started
        )
        connection.publish(session)
        connector.log_in(session)
        session.refresh_capabilities()
        if opened.plan.view.lost_capability(session.capabilities):
            raise WriteError("state_changed", "the mailbox changed since the proposal")
        try:
            opened.operation.recheck(session, opened.plan)
        except (WriteError, QueryError) as error:
            if error.code == "not_found":
                raise WriteError(
                    "state_changed", "the mailbox changed since the proposal"
                ) from None
            raise
        return session

    def _apply(self, opened: _Open, connection: _Connection, session: WriteSession) -> Outcome:
        """The write mark is set: every path from here answers with a result."""
        run = Run(session)
        outcome: Outcome | None = None
        recorded = False
        try:
            try:
                outcome = _settle(opened.operation.apply(run, opened.plan), run, opened.scope)
            except Exception:
                steps = run.steps
                outcome = Outcome(
                    "unknown" if steps else "not_done", steps=steps, notes=("apply_failed",)
                )
            connection.end()
        finally:
            recorded = self._result(
                opened,
                outcome.outcome if outcome is not None else "unknown",
                steps=run.steps,
            )
        if not recorded:
            outcome = replace(outcome, notes=(*outcome.notes, "audit_incomplete"))
        return outcome

    def _result(
        self,
        opened: _Open,
        outcome: str,
        *,
        steps: tuple[StepReport, ...] = (),
        error_code: str | None = None,
    ) -> bool:
        """Append the ``result`` line; False if it could not be written. Never raises."""
        try:
            self._audit.append(
                opened.record(
                    "result",
                    outcome=outcome,
                    steps=tuple(_step_token(step) for step in steps),
                    error_code=error_code,
                )
            )
        except Exception:
            return False
        return True
