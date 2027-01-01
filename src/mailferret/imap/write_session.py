"""The connection of one commit: ``WriteSession`` behind the write guard (A§6, T-28).

``send`` runs on the worker thread; only ``expire`` and ``close`` may come from another.
"""

from __future__ import annotations

import imaplib
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any

from mailferret.imap.errors import (
    CommandRejected,
    ConnectionDropped,
    DeadlineExceeded,
    ReadOnlyViolation,
    ServerError,
)
from mailferret.imap.guard import GuardMixin
from mailferret.imap.handle import ConnectHandle
from mailferret.imap.session import GuardedSession
from mailferret.imap.tls import TlsMode
from mailferret.imap.transport import GuardedPlain, GuardedTLS, _Client, _connect
from mailferret.imap.write_grammar import (
    SPECIAL_USES,
    WRITE_POLICY,
    CopyUid,
    Step,
    WriteLine,
    WriteRefused,
    WriteScope,
    WriteVerb,
    copyuid_of,
    failure_code,
    is_read_only,
    parse_write,
    read_copyuid,
    wire_name,
)
from mailferret.limits import DEADLINE_MARGIN_MAX_SECONDS, Limits

_UID_STEPS = frozenset({WriteVerb.MOVE, WriteVerb.COPY, WriteVerb.STORE_DELETED, WriteVerb.EXPUNGE})
_TRANSFERS = frozenset({WriteVerb.MOVE, WriteVerb.COPY})


@dataclass(frozen=True)
class StepResult:
    """The server's tagged answer to one write command.

    ``copied`` (``MOVE`` and ``COPY`` only) is source UID to new UID; None if the server sent no
    ``COPYUID`` or a malformed one. A ``MOVE`` answered ``NO`` may still have one.
    """

    ok: bool
    server_code: str | None = None
    copied: Mapping[int, int] | None = None


@dataclass(frozen=True)
class Selected:
    """``writable`` is False for a ``READ-ONLY`` answer, which has no ``uidvalidity``."""

    uidvalidity: int | None
    writable: bool


@dataclass
class _Pending:
    tag: bytes
    index: int | None  # None: the SELECT
    codes: set[CopyUid] = field(default_factory=set)


@dataclass
class _Progress:
    scope: WriteScope
    begun: bool = False
    select_sent: bool = False
    selected: bool = False
    read_only: bool = False
    next_step: int = 0
    sent: int | None = None  # the last step whose line may have left
    pending: _Pending | None = None
    results: dict[int, StepResult] = field(default_factory=dict)


class WriteGuardMixin(GuardMixin):
    """The read guard with the write policy, plus what one line does not say: which command of
    the scope is next, whether the one it depends on succeeded, and the selected folder.

    Until a scope is bound no ``SELECT`` and no write command passes.
    """

    policy = WRITE_POLICY
    _progress: _Progress | None = None

    def bind(self, scope: WriteScope) -> None:
        if self._progress is not None:
            raise WriteRefused("out_of_scope")
        self._progress = _Progress(scope)

    def _vet_armed(self, data: bytes) -> None:
        command = parse_write(data, self._mf.tag)
        index: int | None = None
        if command is not None:
            progress = self._progress
            if progress is None:
                raise WriteRefused("out_of_scope")
            if command.verb is None:
                source = progress.scope.source
                if progress.select_sent or source is None or command.name != wire_name(source):
                    raise WriteRefused("out_of_scope")
                progress.select_sent = True
                progress.pending = _Pending(self._mf.tag, None)
            else:
                index = self._admit(progress, command)
                progress.next_step = index + 1
                progress.pending = _Pending(self._mf.tag, index)
        super()._vet_armed(data)
        if index is not None and self._progress is not None:
            self._progress.sent = index

    @staticmethod
    def _admit(progress: _Progress, command: WriteLine) -> int:
        verb, uids = command.verb, command.uids
        if not progress.begun:
            raise WriteRefused("not_begun")
        steps = progress.scope.steps
        index = progress.next_step
        if index >= len(steps):
            raise WriteRefused("out_of_scope")
        step = steps[index]
        expected = None if step.name is None else wire_name(step.name)
        new_name = None if step.new_name is None else wire_name(step.new_name)
        given = (verb, command.name, uids, command.use, command.new_name)
        if given != (step.verb, expected, step.uids, step.use, new_name):
            raise WriteRefused("out_of_scope")
        if verb in _UID_STEPS and not (progress.selected and not progress.read_only):
            raise WriteRefused("source_not_writable")
        if step.after is not None:
            before = progress.results.get(step.after)
            if before is None or not before.ok:
                raise WriteRefused("dependency_unmet")
            if verb is WriteVerb.STORE_DELETED and set(before.copied or ()) != set(uids):
                raise WriteRefused("dependency_unmet")
        return index

    def _note_line(self, text: bytes) -> None:
        trailer = self._mf.expect_trailer
        super()._note_line(text)
        if not trailer:
            self._observe(text)

    def _observe(self, text: bytes) -> None:
        progress = self._progress
        if progress is None:
            return
        tag = self._mf.tag
        if is_read_only(text, tag):
            progress.read_only = True
        pending = progress.pending
        if pending is None or pending.tag != tag:
            return
        code = copyuid_of(text, tag)
        if code is not None and len(pending.codes) < 2:
            pending.codes.add(code)
        completion = self._mf.completion
        if completion is None or not text.startswith(tag + b" "):
            return
        progress.pending = None
        ok = completion == "OK"
        if pending.index is None:
            progress.selected = ok
            return
        step = progress.scope.steps[pending.index]
        progress.results[pending.index] = StepResult(
            ok,
            None if ok else failure_code(text, tag),
            self._copied(progress.scope, step, pending.codes),
        )

    @staticmethod
    def _copied(scope: WriteScope, step: Step, codes: set[CopyUid]) -> Mapping[int, int] | None:
        """Two codes that differ count as none."""
        if step.verb not in _TRANSFERS or len(codes) != 1 or scope.target_uidvalidity is None:
            return None
        pairs = read_copyuid(
            next(iter(codes)),
            approved=frozenset(step.uids),
            uidvalidity=scope.target_uidvalidity,
        )
        return None if pairs is None else MappingProxyType(pairs)


class GuardedWritePlain(WriteGuardMixin, GuardedPlain):
    pass


class GuardedWriteTLS(WriteGuardMixin, GuardedTLS):
    pass


class _WriteClient(_Client):
    _plain_cls = GuardedWritePlain
    _tls_cls = GuardedWriteTLS


class WriteSession(GuardedSession):
    """One commit: the read methods (not ``examine``), one ``SELECT`` and the scope's commands.

    Built by ``connect_write`` only, used once, ended with ``logout``. A dropped connection is
    never re-opened.
    """

    _deadline: float
    _started: float
    _clock: Callable[[], float]
    _wall: Callable[[], float]
    _scope: WriteScope | None = None
    _wrote = False

    def _bind(
        self,
        scope: WriteScope,
        *,
        deadline: float,
        started: float,
        clock: Callable[[], float],
        wall: Callable[[], float],
    ) -> None:
        self._imap.bind(scope)
        self._scope = scope
        self._deadline, self._started = deadline, started
        self._clock, self._wall = clock, wall

    @property
    def scope(self) -> WriteScope:
        if self._scope is None:
            raise WriteRefused("out_of_scope")
        return self._scope

    @property
    def wrote(self) -> bool:
        """The "sent" mark: once True, the commit's answer is a result, never an error."""
        return self._wrote

    def begin_write(self) -> None:
        """Set the mark before the first write command, or raise with nothing changed.

        ``DeadlineExceeded`` if the session has expired, the deadline is near, or the wall clock
        says `L-13` has passed since the commit started.
        """
        budget = self._limits.tool_deadline_seconds
        margin = min(DEADLINE_MARGIN_MAX_SECONDS, budget / 4)
        if self._scope is None:
            raise WriteRefused("out_of_scope")
        with self._mark:
            if (
                self._expired
                or self._deadline - self._clock() <= margin
                or self._wall() - self._started >= budget
            ):
                raise DeadlineExceeded
            if self._imap.discarded:
                raise ReadOnlyViolation("session_discarded")
            self._imap._progress.begun = True
            self._wrote = True

    def select_source(self) -> Selected:
        """``SELECT`` of the scope's source; a tagged ``NO`` raises ``CommandRejected``."""
        source = self.scope.source or ""
        return self._run(None, lambda c: self._select(c, source))

    def _select(self, client: Any, source: str) -> Selected:
        try:
            info = client.select_folder(source)
        except imaplib.IMAP4.readonly:
            # Left in place it makes imaplib raise again on every later command, LOGOUT too.
            client._imap.untagged_responses.pop("READ-ONLY", None)
            return Selected(None, False)
        uidvalidity = info.get(b"UIDVALIDITY")
        return Selected(
            uidvalidity if type(uidvalidity) is int else None, not self._imap._progress.read_only
        )

    def send(self, step: Step) -> StepResult:
        """Send one command of the scope; the guard refuses any other, or out of turn.

        A tagged ``NO`` or ``BAD`` is a result. Any other failure raises ``SessionError``, and
        the command's outcome is then unknown. A ``ReadOnlyViolation`` alone means it was not
        sent.
        """
        progress = self._imap._progress
        index = progress.next_step if progress is not None else 0
        lost = False
        try:
            self._run(None, lambda c: _issue(c, step))
        except CommandRejected:
            refused: StepResult | None = progress.results.get(index)
            if refused is None or refused.ok:
                raise
            return refused
        except ReadOnlyViolation:
            # A ``close`` from another thread makes the guard refuse to read the answer.
            if progress is None or progress.sent != index:
                raise
            lost = True
        if lost:
            raise ConnectionDropped
        result: StepResult | None = progress.results.get(index)
        if result is None or not result.ok:
            self.close()
            raise ServerError(session_usable=False)
        return result


def _issue(client: Any, step: Step) -> None:
    name, uids = step.name or "", list(step.uids)
    match step.verb:
        case WriteVerb.MOVE:
            client.move(uids, name)
        case WriteVerb.COPY:
            client.copy(uids, name)
        case WriteVerb.STORE_DELETED:
            client.add_flags(uids, [b"\\Deleted"], silent=True)
        case WriteVerb.EXPUNGE:
            client.uid_expunge(uids)
        case WriteVerb.CREATE if step.use is not None:
            _create_special(client, name, SPECIAL_USES[step.use])
        case WriteVerb.CREATE:
            client.create_folder(name)
        case WriteVerb.DELETE:
            client.delete_folder(name)
        case WriteVerb.RENAME:
            client.rename_folder(name, step.new_name or "")
        case WriteVerb.SUBSCRIBE:
            client.subscribe_folder(name)
        case WriteVerb.UNSUBSCRIBE:
            client.unsubscribe_folder(name)


def _create_special(client: Any, name: str, attribute: str) -> None:
    """RFC 6154 ``CREATE``; imapclient has no call for it."""
    quoted = wire_name(name).replace(b"\\", b"\\\\").replace(b'"', b'\\"')
    status, _ = client._imap.xatom("CREATE", b'"' + quoted + b'"', f"(USE ({attribute}))")
    if status != "OK":
        raise imaplib.IMAP4.error("CREATE")


def connect_write(
    host: str,
    port: int,
    mode: TlsMode,
    *,
    scope: WriteScope,
    deadline: float,
    started: float,
    limits: Limits,
    ca_file: Path | None = None,
    handle: ConnectHandle | None = None,
    clock: Callable[[], float] = time.monotonic,
    wall: Callable[[], float] = time.time,
) -> WriteSession:
    """``connect`` for one commit: same TLS, hook and liveness checks, the write guard.

    ``deadline`` is the `L-13` end on ``clock``, ``started`` the ``wall`` time the commit began.
    The caller arms the timer that expires ``handle`` and then the session, and logs in.
    """
    if type(scope) is not WriteScope:
        raise TypeError("scope must be a WriteScope")
    session = _connect(
        host,
        port,
        mode,
        limits=limits,
        ca_file=ca_file,
        handle=handle,
        client_cls=_WriteClient,
        session_cls=WriteSession,
        policy=WRITE_POLICY,
    )
    session._bind(scope, deadline=deadline, started=started, clock=clock, wall=wall)
    return session
