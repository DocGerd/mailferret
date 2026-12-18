"""The read-only guard and read caps, as one mixin on imaplib's ``IMAP4`` (A§2.2, A§6, R1-R5).

``_command`` is not a choke point: imapclient sends SEARCH, SORT and THREAD through
``_new_tag`` + ``send``. So ``_new_tag`` arms the guard, every ``send`` passes the gate, and
``read`` and ``readline`` enforce the caps. After any guard, breach or liveness failure the
session is dead: it never sends or reads again.
"""

from __future__ import annotations

import imaplib
import re
import socket
import traceback
from dataclasses import dataclass, field, replace
from typing import Any, ClassVar, Final, NoReturn

from mailferret.imap import grammar
from mailferret.imap.caps import CommandCaps, LiteralItem, default_caps
from mailferret.imap.errors import (
    BreachKind,
    HookBypassed,
    LimitBreach,
    ReadOnlyViolation,
    ViolationReason,
)
from mailferret.imap.handle import ConnectHandle
from mailferret.imap.probe import PreTlsBytes, bytes_pending
from mailferret.limits import CEILINGS, LINE_OVERHEAD_BYTES, Limits

_LITERAL_END: Final = re.compile(rb"\{(\d+)\}\Z")
# The digits of the largest literal any cap can admit; a longer run is padding or a lie.
_MAX_LITERAL_DIGITS: Final = len(str(max(CEILINGS[str(item.value[1])] for item in LiteralItem)))
# imaplib counts parentheses outside quoted strings to tell a response that is still open.
_QUOTED: Final = re.compile(rb'"(?:[^"\\]|\\.)*+"')
# The phases in which ``_new_tag`` may arm a command; every other one is a command still in
# flight, until its tagged completion has been read.
_REARMABLE: Final = frozenset({"closed", "armed"})
# An honest burst after another client expunged many messages: charged to the response total
# (`L-26`) like any line, but not to the line total (`L-32`), which bounds parse amplification.
_EXPUNGE_LINE: Final = re.compile(rb"\* [1-9][0-9]{0,9} EXPUNGE")


@dataclass
class _State:
    limits: Limits
    caps: CommandCaps
    next_caps: CommandCaps | None = None
    phase: str = "closed"  # closed | armed | open | await | literal | auth | response
    tag: bytes = b""
    tail: bytes = b""
    literal_left: int = 0
    budget: int = 0
    line_budget: int = 0
    vetted: set[bytes] = field(default_factory=set)
    vetted_total: int = 0
    completions: int = 0
    lines_read: int = 0
    greeting_lines: int | None = None
    starttls_probed: bool = False
    pending_literal: int | None = None
    expect_trailer: bool = False
    open_parens: int = 0
    completion: str | None = None
    finished: bytes = b""  # tag whose completion was read, still owed to _command_complete
    dead: bool = False
    dropped: bool = False
    timed_out: bool = False


def tagre_of(imap: object) -> re.Pattern[bytes] | None:
    """imaplib's tagged-response pattern if it still has the ``tag`` and ``type`` groups."""
    pattern = getattr(imap, "tagre", None)
    if isinstance(pattern, re.Pattern) and {"tag", "type"} <= set(pattern.groupindex):
        return pattern
    return None


def apply_line_cap(limits: Limits) -> None:
    """Set ``imaplib._MAXLINE`` from `L-20`; process-global, so ``readline`` checks it too."""
    imaplib._MAXLINE = limits.max_line_bytes  # type: ignore[attr-defined]


class GuardMixin(imaplib.IMAP4):
    """Put in front of ``IMAP4WithTimeout`` and ``IMAP4_TLS``; needs ``limits=`` at construction."""

    # Chosen by the class, never by an instance, argument or config value (A§6).
    policy: ClassVar[grammar.ReadPolicy] = grammar.READ_POLICY

    def __init__(
        self, *args: Any, limits: Limits, handle: ConnectHandle | None = None, **kwargs: Any
    ) -> None:
        self._mf = _State(limits=limits, caps=default_caps(limits))
        self._handle = handle
        super().__init__(*args, **kwargs)

    @property
    def debug(self) -> int:
        return 0

    @debug.setter
    def debug(self, value: int) -> None:
        """imapclient sets 5 after construction; stay at 0 so nothing is ever logged."""

    @property
    def last_completion(self) -> str | None:
        """The type (OK, NO, BAD) of the last tagged completion read for the armed tag."""
        return self._mf.completion

    @property
    def connection_lost(self) -> bool:
        """The socket reached EOF or failed (never a timeout) during the armed command."""
        return self._mf.dropped

    @property
    def timed_out(self) -> bool:
        """An `L-11` or `L-12` timeout hit the socket in the armed command, whatever wrapped it."""
        return self._mf.timed_out

    @property
    def commands_started(self) -> int:
        """Command lines the guard has vetted, so a caller can tell whether bytes left."""
        return self._mf.vetted_total

    @property
    def discarded(self) -> bool:
        return self._mf.dead

    def arm_caps(self, caps: CommandCaps) -> None:
        """Caps for the next command only; ``_new_tag`` consumes them.

        A caller's caps never exceed the session's own limit for the item they name (`L-01`,
        `L-02`, `L-05`, `L-08`; any other name is held to `L-01`), nor `L-26` and `L-32`.
        """
        limits = self._mf.limits
        item = LiteralItem.for_limit(caps.limit) or LiteralItem.MESSAGE
        literal_cap = min(caps.literal_cap, item.cap(limits))
        self._mf.next_caps = replace(
            caps,
            literal_cap=literal_cap,
            limit=item.limit_id,
            total=min(caps.total, limits.max_command_response_bytes),
            line_total=min(caps.line_total, limits.max_response_line_bytes),
        )

    def discard(self) -> None:
        """Terminal: nothing is sent or read afterwards."""
        self._mf.dead = True
        self.literal = None

    def verify_liveness(self, *, starttls: bool) -> None:
        """Each hook ran before LOGIN; raises ``HookBypassed`` and discards on a miss."""
        s = self._mf
        if not s.greeting_lines:
            self._bypassed("greeting")
        if s.vetted_total < 1:
            self._bypassed("send")
        if s.completions < 1:
            self._bypassed("command_complete")
        if starttls and not s.starttls_probed:
            self._bypassed("starttls_probe")
        if self.debug != 0:
            self._bypassed("debug")

    def _log(self, line: str) -> None:
        """imaplib's ring of the last ten command and response lines, a LOGIN included (T-02).

        Kept in ``_cmd_log`` whatever ``debug`` says; this session keeps nothing.
        """

    def clear_command_log(self) -> None:
        log = getattr(self, "_cmd_log", None)
        if isinstance(log, dict):
            log.clear()

    def _publish(self, sock: socket.socket) -> socket.socket:
        """Hand the fresh socket to the `L-13` deadline; it is closed unused if refused."""
        if self._handle is not None:
            try:
                self._handle.register(sock)
            except BaseException:
                sock.close()
                raise
        return sock

    def _violate(self, reason: ViolationReason) -> NoReturn:
        raise ReadOnlyViolation(reason)

    def _breach(self, kind: BreachKind, limit: str) -> NoReturn:
        self._mf.dead = True
        raise LimitBreach(kind, limit)

    def _bypassed(self, check: str) -> NoReturn:
        self._mf.dead = True
        raise HookBypassed(check)

    def _lost(self, exc: OSError) -> None:
        """Remember why the socket failed: imaplib re-raises a ``send`` failure as ``abort``."""
        if isinstance(exc, TimeoutError):
            self._mf.timed_out = True
        else:
            self._mf.dropped = True

    def _alive(self) -> None:
        if self._mf.dead:
            raise ReadOnlyViolation("session_discarded")

    def _command(self, name: str, *args: Any) -> Any:  # a clearer error only; send is the gate
        try:
            self._alive()
            try:
                type(self).policy.vet_name(name, args[0] if args else None)
            except ReadOnlyViolation:
                self._mf.dead = True
                raise
            return super()._command(name, *args)  # type: ignore[misc]
        except BaseException as exc:
            # The finished callee frames still hold the command's arguments.
            traceback.clear_frames(exc.__traceback__)
            raise
        finally:
            # An authenticator closure holds the secret; imaplib has moved it to a local by now.
            self.literal = None
            del args

    def _new_tag(self) -> bytes:
        self._alive()
        s = self._mf
        if s.phase not in _REARMABLE:
            self._mf.dead = True
            self._violate("command_in_flight")
        if s.greeting_lines is None:
            s.greeting_lines = s.lines_read
        s.phase = "armed"
        s.tail = b""
        s.literal_left = 0
        s.budget = 0
        s.line_budget = 0
        s.caps, s.next_caps = s.next_caps or default_caps(s.limits), None
        s.pending_literal = None
        s.expect_trailer = False
        s.open_parens = 0
        s.completion = None
        s.finished = b""
        s.dropped = False
        s.timed_out = False
        self.untagged_responses.clear()
        tag: bytes = super()._new_tag()  # type: ignore[misc]
        s.tag = tag
        return tag

    def send(self, data: bytes) -> None:  # type: ignore[override]
        self._alive()
        if not isinstance(data, bytes):
            self._mf.dead = True
            self._violate("unparseable_command")
        data = bytes(data)
        try:
            self._gate(data)
        except ReadOnlyViolation:
            self._mf.dead = True
            raise
        try:
            super().send(data)
        except OSError as exc:
            self._lost(exc)
            raise

    def _gate(self, data: bytes) -> None:
        s = self._mf
        phase = s.phase
        if phase == "armed":
            self._vet_armed(data)
        elif phase == "open":
            self._vet_fragment(data)
        elif phase == "literal":
            if len(data) != s.literal_left:
                self._violate("literal_length_mismatch")
            s.phase = "open"
            s.tail = b""
        elif phase == "auth":
            if not type(self).policy.is_auth_reply(data):
                self._violate("send_outside_command")
        elif phase == "await":
            self._violate("literal_before_continuation")
        else:
            self._violate("send_outside_command")

    def _vet_armed(self, data: bytes) -> None:
        s = self._mf
        command = type(self).policy.parse_armed(data, s.tag)
        s.vetted.add(s.tag)
        s.vetted_total += 1
        if command.verb not in type(self).policy.raw_verbs:
            s.phase = "auth" if command.verb == "AUTHENTICATE" else "response"
        elif command.announced is not None:
            s.phase, s.literal_left = "await", command.announced
        else:
            s.phase = "response" if command.terminated else "open"
            s.tail = grammar.pending(data)

    def _vet_fragment(self, data: bytes) -> None:
        """Mid-command shapes of SEARCH, SORT and THREAD: text, a literal announcement, CRLF."""
        s = self._mf
        line = grammar.split_line(data)
        if not line.terminated:
            s.tail = grammar.pending(s.tail + line.content)
            return
        announced = grammar.announcement(s.tail + line.content)
        if announced is None:
            s.phase = "response"
        else:
            s.phase, s.literal_left = "await", announced

    def _charge(self, size: int) -> None:
        s = self._mf
        s.budget += size
        if s.budget > s.caps.total:
            self._breach("response_over_total", "L-26")

    def read(self, size: int) -> bytes:
        self._alive()
        s = self._mf
        if s.pending_literal != size:
            self._bypassed("literal_read")
        if size > s.caps.literal_cap:
            self._breach("literal_over_cap", s.caps.limit)
        self._charge(size)
        try:
            data: bytes = super().read(size)
        except OSError as exc:
            self._lost(exc)
            raise
        if len(data) != size:
            s.dropped = True
            raise self.abort("socket error: EOF")
        s.pending_literal = None
        s.expect_trailer = True
        return data

    def readline(self) -> bytes:
        self._alive()
        s = self._mf
        if s.pending_literal is not None:
            self._bypassed("literal_read")
        overlong = False
        try:
            line: bytes = super().readline()
        except imaplib.IMAP4.error as exc:
            if isinstance(exc, imaplib.IMAP4.abort):
                raise
            overlong = True
        except OSError as exc:
            self._lost(exc)
            raise
        if overlong:
            self._breach("line_over_limit", "L-20")
        if not line:
            s.dropped = True  # EOF: imaplib raises its abort one frame above this hook
            return line
        s.lines_read += 1
        if len(line) > s.limits.max_line_bytes:
            self._breach("line_over_limit", "L-20")
        text = line[:-2] if line.endswith(b"\r\n") else line
        self._charge(len(line) + LINE_OVERHEAD_BYTES)
        if _EXPUNGE_LINE.fullmatch(text) is None:
            s.line_budget += len(line) + LINE_OVERHEAD_BYTES
            if s.line_budget > s.caps.line_total:
                self._breach("response_over_line_total", "L-32")
        self._note_line(text)
        return line

    def _note_line(self, text: bytes) -> None:
        s = self._mf
        tagre = tagre_of(self)
        if tagre is None:
            self._bypassed("tagre")
        if s.expect_trailer:
            # Whatever follows a literal is its trailer, as imaplib reads it.
            s.expect_trailer = False
            if not text and s.open_parens > 0:
                # imaplib skips this blank line and takes the next one as the trailer.
                s.dead = True
                raise self.abort("blank line after a literal inside an open response")
            self._announce(text, first=False)
            return
        match = tagre.match(text)
        if match is not None:
            tag = match.group("tag")
            if tag not in s.vetted:
                self._bypassed("unvetted_tag")
            if tag == s.tag:
                s.vetted.discard(tag)
                s.finished = tag
                s.completion = match.group("type").decode("ascii", "replace")
                s.phase = "closed"
        elif s.phase == "await" and text.startswith(b"+"):
            s.phase = "literal"
        elif text.startswith(b"*"):
            self._announce(text, first=True)

    def _announce(self, text: bytes, *, first: bool) -> None:
        """A line ending in ``{n}`` is followed by ``n`` literal bytes."""
        s = self._mf
        s.pending_literal = None
        if first:
            s.open_parens = 0
        announced = _LITERAL_END.search(text)
        if announced is not None:
            digits = announced.group(1)
            if len(digits) > _MAX_LITERAL_DIGITS:  # imaplib's int() would take the raw run
                self._breach("literal_over_cap", s.caps.limit)
            s.pending_literal = int(digits)
            unquoted = _QUOTED.sub(b"", text)
            s.open_parens += unquoted.count(b"(") - unquoted.count(b")")

    def _command_complete(self, name: str, tag: bytes) -> Any:
        self._alive()
        s = self._mf
        if tag not in s.vetted and tag != s.finished:
            self._bypassed("unvetted_tag")
        try:
            result = super()._command_complete(name, tag)  # type: ignore[misc]
        finally:
            s.vetted.discard(tag)
            s.finished = b""
        s.completions += 1
        if name == "STARTTLS" and result[0] == "OK":
            self.untagged_responses.clear()
            if bytes_pending(self):
                s.dead = True
                raise PreTlsBytes
            s.starttls_probed = True
        return result
