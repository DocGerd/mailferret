"""The contract between the write engine, the operations and ``server/`` (A§2.5).

One instance per operation module, exported as ``OPERATION``. The engine owns proposals,
approval, audit, rate, the commit slot, the connection and the deadline; an operation touches
none of them and imports ``api`` and ``folders``, never ``engine``.

``plan(session, request, policy, deadline)`` resolves and validates over the read session. It has
no side effect (it may be re-run after a dropped connection). ``request`` is the operation's own
type. It returns a ``Plan`` (usually a subclass with the bound facts):

- ``policy``: the one passed in. ``view``: ``folders.load_view(session, policy)``.
- ``folders``: ``FolderRef(role, server name)``. ``move``/``trash``: one ``source``, one
  ``target``; ``create_folder``: one ``create`` per missing level, top first; ``delete_folder``:
  one ``delete``; ``rename_folder``: see below. Folder names go here and nowhere else.
- ``count``: messages (``create_folder``, ``rename_folder``: folders; ``delete_folder``: 0).
  ``uids``: the messages.
- ``messages``: exactly one ``PreviewMessage`` per UID for ``move``/``trash``; the engine cleans
  and cuts (`L-99`) the strings.
- ``facts``: extra preview values; ``notes``: fixed codes. The engine adds the view's notes.

``recheck(session, plan)`` compares every bound fact first, then every rule, on the write
session, raising ``WriteError``; ``not_found`` becomes ``state_changed``. A move selects its
source here (``session.select_source()``). The engine calls ``begin_write()`` afterwards with
nothing in between, so whatever must be last (a ``STATUS`` before ``DELETE``) is the last thing
``recheck`` sends.

``scope(plan)`` is called once, at propose: the commands the commit may send, matching
``folders`` and ``uids``.

``apply(run, plan)`` sends the scope's steps through ``run.send`` (which never raises for a send)
and reads back over ``run.session`` unless ``run.lost``. It returns an ``Outcome``; the engine
sets ``steps`` and corrects an ``outcome`` the steps do not support: an unanswered step makes it
``unknown``; ``done`` needs an OK for every step of the scope except (UN)SUBSCRIBE, else it is
``partial``, or ``not_done`` when none of them succeeded; ``not_done`` with one that succeeded is
``partial``.

``Plan.method`` is ``"move"`` for a ``MOVE`` scope, ``"copy_delete"`` for a copy-delete scope,
``"in_place"`` or ``"new_parent"`` for a ``RENAME`` scope and ``None`` for every other.

A ``rename_folder`` plan, which the engine checks against its scope:

- ``folders``: one ``FolderRef("rename", old, new_name=new)`` per affected folder, full server
  names, the renamed folder first: it and every ``view.entries`` name that starts with it plus
  its delimiter, each once. The delimiter is that of its entry. At most
  ``policy.max_rename_folders`` (`L-104`). No ``special_use``.
- ``target`` being the first ``new_name``: each ``new_name`` is ``target`` plus the rest of the old
  name, differs from it and is unique; ``target`` is not below the folder.
- ``method``: ``in_place`` if both have the same parent, else ``new_parent``.
- ``count == len(folders)``; no ``uids`` or ``messages``; ``uidvalidity`` is None.
- ``scope``: ``WriteScope.rename(first old, target, subscribed)``, ``subscribed`` among the old
  names.

The proposal document ``mailferret approve`` renders, built by the engine alone:

- ``targets = {"folders": [{"role": "source"|"target"|"create"|"delete"|"rename", "name":
  server spelling}, ...non-empty], "count": int >= 0}``; a folder that gets a special use also
  has ``"special_use": "archive"|"drafts"|"sent"``; a ``rename`` entry is exactly ``role``,
  ``name`` and ``new_name``.
- every other key of ``preview`` (``facts``, ``messages``, ``notes``, ``method``,
  ``uidvalidity``) matches ``[a-z][a-z0-9_]{0,31}``; values are JSON, nested at most
  ``MAX_DOCUMENT_DEPTH`` containers deep, ``preview`` itself counted.
- ``preview.messages = [{"uid", "date", "size", "subject", "sender"}]``; a missing string is
  ``""``, a missing size ``null``.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final, Literal, Protocol

from mailferret.approval import JsonObject
from mailferret.imap import ConnectHandle, ReadOnlySession
from mailferret.imap.write_grammar import Step, WriteRefused, WriteScope, WriteVerb
from mailferret.imap.write_session import WriteSession
from mailferret.limits import (
    WRITE_MAX_MESSAGES_DEFAULT,
    WRITE_MAX_RENAME_FOLDERS_DEFAULT,
    Limits,
)
from mailferret.query.deadline import Deadline

if TYPE_CHECKING:
    from mailferret.write.folders import FolderView

MAX_DOCUMENT_DEPTH: Final = 8

WriteErrorCode = Literal[
    "approval_required",
    "proposal_invalid",
    "state_changed",
    "refused",
    "invalid_input",
    "limit_exceeded",
    "not_found",
    "timeout",
]


class WriteError(Exception):
    """No write command was sent. The message is fixed text, never mail- or server-derived."""

    def __init__(self, code: WriteErrorCode, message: str = "", limit: str | None = None) -> None:
        super().__init__(message or code)
        self.code: WriteErrorCode = code
        self.limit = limit


@dataclass(frozen=True)
class WritePolicy:
    account: str
    operations: frozenset[str]
    trash_folder: str | None = None
    protected_folders: tuple[str, ...] = ()
    max_messages: int = WRITE_MAX_MESSAGES_DEFAULT
    limits: Limits = field(default_factory=Limits)
    max_rename_folders: int = WRITE_MAX_RENAME_FOLDERS_DEFAULT


Role = Literal["source", "target", "create", "delete", "rename"]


@dataclass(frozen=True)
class FolderRef:
    role: Role
    name: str
    special_use: str | None = None
    """A key of ``SPECIAL_USES``; only on the last ``create``."""
    new_name: str | None = None
    """The full new server name; on every ``rename`` and on no other role."""


@dataclass(frozen=True)
class PreviewMessage:
    uid: int
    date: str | None = None
    size: int | None = None
    subject: str | None = None
    sender: str | None = None


@dataclass(frozen=True, kw_only=True)
class Plan:
    policy: WritePolicy
    view: FolderView
    folders: tuple[FolderRef, ...]
    count: int
    uids: tuple[int, ...] = ()
    uidvalidity: int | None = None
    method: str | None = None
    facts: JsonObject = field(default_factory=dict)
    messages: tuple[PreviewMessage, ...] = ()
    notes: tuple[str, ...] = ()


StepStatus = Literal["ok", "refused", "unknown"]
OutcomeKind = Literal["done", "partial", "not_done", "unknown"]
MessageStateKind = Literal["moved", "in_source", "copied", "copied_marked_deleted", "unknown"]


@dataclass(frozen=True)
class StepReport:
    command: str
    status: StepStatus
    server_code: str | None = None


@dataclass(frozen=True)
class Sent:
    """``not_sent``: nothing left for this step. ``copied``: source UID to new UID."""

    status: Literal["ok", "refused", "unknown", "not_sent"]
    server_code: str | None = None
    copied: Mapping[int, int] | None = None


@dataclass(frozen=True)
class MessageState:
    """``folder``, ``uidvalidity`` and ``new_uid`` only when the server reported the copy."""

    uid: int
    state: MessageStateKind
    folder: str | None = None
    uidvalidity: int | None = None
    new_uid: int | None = None


@dataclass(frozen=True)
class FolderState:
    name: str
    state: str
    new_name: str | None = None


@dataclass(frozen=True)
class Outcome:
    outcome: OutcomeKind
    messages: tuple[MessageState, ...] = ()
    folders: tuple[FolderState, ...] = ()
    notes: tuple[str, ...] = ()
    steps: tuple[StepReport, ...] = ()


# A refusal of these leaves the operation itself done.
SUBSCRIPTION_VERBS: Final = frozenset({WriteVerb.SUBSCRIBE, WriteVerb.UNSUBSCRIBE})


class Run:
    """The write commands of one commit: classified, recorded, stopped after a failure."""

    def __init__(self, session: WriteSession) -> None:
        self.session = session
        self.lost = False
        self.guard_refused = False
        self._stopped = False
        self._steps: list[StepReport] = []
        self._succeeded: list[Step] = []

    @property
    def succeeded(self) -> tuple[Step, ...]:
        """The steps the server answered with OK."""
        return tuple(self._succeeded)

    @property
    def steps(self) -> tuple[StepReport, ...]:
        return tuple(self._steps)

    def send(self, step: Step) -> Sent:
        """Never raises for a send. ``lost``: the session is unusable, so no read-back."""
        if self.lost or self._stopped:
            return Sent("not_sent")
        try:
            result = self.session.send(step)
        except WriteRefused:
            # The guard's refusal discards the session too.
            self.lost = self.guard_refused = True
            return Sent("not_sent")
        except Exception:
            self.lost = True
            self._steps.append(StepReport(step.verb.value, "unknown"))
            return Sent("unknown")
        status: StepStatus = "ok" if result.ok else "refused"
        if result.ok:
            self._succeeded.append(step)
        self._steps.append(StepReport(step.verb.value, status, result.server_code))
        if not result.ok and step.verb not in SUBSCRIPTION_VERBS:
            self._stopped = True
        return Sent(status, result.server_code, result.copied)


class Operation[P: Plan](Protocol):
    @property
    def name(self) -> str: ...

    def plan(
        self,
        session: ReadOnlySession,
        request: Any,
        policy: WritePolicy,
        deadline: Deadline,
    ) -> P: ...

    def recheck(self, session: WriteSession, plan: P) -> None: ...

    def scope(self, plan: P) -> WriteScope: ...

    def apply(self, run: Run, plan: P) -> Outcome: ...


class Connector(Protocol):
    """One per account. ``deadline`` is on the engine's ``clock``; the engine arms the timer
    that expires ``handle`` and then the session."""

    def connect(
        self, scope: WriteScope, handle: ConnectHandle, *, deadline: float, started: float
    ) -> WriteSession: ...

    def log_in(self, session: WriteSession) -> None: ...


# Runs ``work`` on the account's read session, possibly more than once.
type Read[T] = Callable[[Callable[[ReadOnlySession], T]], T]


class StubOperation:
    """Stands in until the operation's own task."""

    def __init__(self, name: str) -> None:
        self.name = name

    def _refuse(self) -> WriteError:
        return WriteError("refused", "this operation is not available in this version")

    def plan(
        self, session: ReadOnlySession, request: Any, policy: WritePolicy, deadline: Deadline
    ) -> Plan:
        raise self._refuse()

    def recheck(self, session: WriteSession, plan: Plan) -> None:
        raise self._refuse()

    def scope(self, plan: Plan) -> WriteScope:
        raise self._refuse()

    def apply(self, run: Run, plan: Plan) -> Outcome:
        raise self._refuse()
