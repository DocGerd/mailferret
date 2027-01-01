"""``GuardedSession`` and ``ReadOnlySession``: the boundary around the one ``IMAPClient`` (A§6).

The raw client is private and never returned. Only read methods exist. Every library failure
is mapped to a fixed-code ``SessionError`` outside the handler, so no server text survives in
``args``, ``__context__`` or ``__cause__`` (T-03, T-21).
"""

from __future__ import annotations

import contextlib
import imaplib
import socket
import threading
import traceback
from collections.abc import Callable
from typing import Any, TypeVar

from imapclient.exceptions import (  # type: ignore[import-untyped]
    IMAPClientAbortError,
    IMAPClientError,
    ProtocolError,
)
from imapclient.imap_utf7 import decode as decode_utf7  # type: ignore[import-untyped]
from imapclient.imap_utf7 import encode as encode_utf7
from imapclient.response_parser import parse_response  # type: ignore[import-untyped]

from mailferret.imap.capabilities import Capabilities, parse_capabilities
from mailferret.imap.caps import CommandCaps, default_caps
from mailferret.imap.errors import (
    CommandRejected,
    ConnectionDropped,
    DeadlineExceeded,
    LoginInputRefused,
    LoginRejected,
    ReadOnlyViolation,
    ServerError,
    SessionError,
    SessionTimeout,
)
from mailferret.limits import Limits

T = TypeVar("T")


def _clear_frames(exc: BaseException) -> None:
    """Clear the finished frames of ``exc`` and of everything it chains to."""
    seen: set[int] = set()
    pending: list[BaseException | None] = [exc]
    while pending:
        link = pending.pop()
        if link is None or id(link) in seen:
            continue
        seen.add(id(link))
        traceback.clear_frames(link.__traceback__)
        pending += [link.__cause__, link.__context__]
        if isinstance(link, BaseExceptionGroup):
            pending += link.exceptions


class _Credentials:
    """The secret pair on its way to the library: given out once, so no frame keeps it."""

    __slots__ = ("_pair",)

    def __init__(self, user: str, password: str) -> None:
        self._pair: tuple[str, str] | None = (user, password)

    def take(self) -> tuple[str, str]:
        pair, self._pair = self._pair, None
        if pair is None:
            raise LoginInputRefused
        return pair

    def clear(self) -> None:
        self._pair = None


class GuardedSession:
    """The shared base: login, lifecycle, read methods and error mapping (A§6).

    Not thread-safe except ``expire`` and ``close``. Never used directly: a connection builds
    a subclass, and no subclass is a subtype of another.
    """

    def __init__(self, client: Any, capabilities: Capabilities, limits: Limits) -> None:
        self._client = client
        self._imap = client._imap
        self._limits = limits
        self._mark = threading.Lock()
        self._expired = False
        self.capabilities = capabilities
        # After a failed login call: whether its command line was vetted and so may have left.
        self.login_sent = False

    @property
    def usable(self) -> bool:
        return not (self._imap.discarded or self._expired)

    def expire(self) -> None:
        """The `L-13` deadline, callable from any thread.

        Marks the session first, then shuts its socket down: the blocked read fails, the worker
        unwinds and the failure is classified as the deadline, never as a drop to reconnect.
        """
        with self._mark:
            self._expired = True
        self._imap.discard()
        self._shutdown_socket()

    def close(self) -> None:
        self._imap.discard()
        self._shutdown_socket()
        with contextlib.suppress(Exception):
            self._client.shutdown()

    def _shutdown_socket(self) -> None:
        # Not SSLSocket.shutdown: it detaches the TLS object first, and a concurrent sendall
        # would then fall back to the plain socket and write in the clear.
        with contextlib.suppress(Exception):
            socket.socket.shutdown(self._imap.sock, socket.SHUT_RDWR)

    def logout(self) -> None:
        try:
            self._run(None, lambda c: c.logout())
        finally:
            self.close()

    def login(self, username: str, password: str) -> None:
        """LOGIN with ``str`` only, and only if imaplib can encode it (T-02).

        imaplib's ASCII encoding raises ``UnicodeEncodeError`` carrying the secret, so anything
        else is refused here, before any byte is built; ``auth/`` routes it to AUTHENTICATE PLAIN.
        """
        if (
            type(username) is not str
            or type(password) is not str
            or not (username.isascii() and password.isascii())
        ):
            del username, password
            raise LoginInputRefused
        creds = _Credentials(username, password)
        del username, password
        self._submit(lambda c: c.login(*creds.take()), creds)

    def plain_login(self, identity: str, password: str) -> None:
        """AUTHENTICATE PLAIN, UTF-8 (RFC 4616); the caller checked ``AUTH=PLAIN``."""
        if type(identity) is not str or type(password) is not str:
            del identity, password
            raise LoginInputRefused
        creds = _Credentials(identity, password)
        del identity, password
        self._submit(lambda c: c.plain_login(*creds.take()), creds)

    def _submit(self, call: Callable[[Any], None], creds: _Credentials) -> None:
        try:
            self._run(None, call, login=True)
        finally:
            creds.clear()

    def refresh_capabilities(self) -> Capabilities:
        """Re-read after login; the post-login set may differ."""
        self.capabilities = parse_capabilities(self._run(None, lambda c: c.capabilities()))
        return self.capabilities

    def noop(self) -> None:
        self._run(None, lambda c: c.noop())

    def namespace(self) -> Any:
        return self._run(None, lambda c: c.namespace())

    def list_folders(self, directory: str = "", pattern: str = "*") -> Any:
        return self._run(None, lambda c: c.list_folders(directory, pattern))

    def list_subscribed(self) -> Any:
        """``LSUB "" "*"``, parsed like ``list_folders``."""
        return self._run(None, lambda c: c.list_sub_folders("", "*"))

    def list_special_use(self) -> Any:
        """``LIST "" "*" RETURN (SPECIAL-USE)``, parsed like ``list_folders`` (RFC 6154).

        imapclient has no call for it and imaplib's ``list`` would quote the return option.
        """
        return self._run(None, self._special_use)

    @staticmethod
    def _special_use(client: Any) -> Any:
        imap = client._imap
        status, _ = imap.xatom("LIST", '""', '"*"', "RETURN", "(SPECIAL-USE)")
        if status != "OK":
            raise imaplib.IMAP4.error("LIST")
        data = [item for item in imap.response("LIST")[1] if item not in (b"", None)]
        parsed = parse_response(data)
        found = []
        for i in range(0, len(parsed), 3):
            entry = tuple(parsed[i : i + 3])
            if len(entry) == 3 and client.folder_encode:
                name = entry[2]
                if isinstance(name, int):
                    name = str(name)
                elif isinstance(name, str | bytes):
                    name = decode_utf7(name)
                entry = (entry[0], entry[1], name)
            found.append(entry)
        return found

    def folder_status(self, folder: str, what: list[str]) -> Any:
        return self._run(None, lambda c: c.folder_status(folder, what))

    def status_answers(self, folder: str, what: list[str]) -> list[tuple[bytes, tuple[Any, ...]]]:
        """Every untagged STATUS answer to one command: (mailbox bytes as sent, items).

        ``folder_status`` keeps the last line's items and drops its mailbox name (T-34). The guard
        empties imaplib's untagged store at each new tag, so no earlier line is among these.
        """
        return self._run(None, lambda c: self._status(c, folder, what))

    @staticmethod
    def _status(client: Any, folder: str, what: list[str]) -> list[tuple[bytes, tuple[Any, ...]]]:
        imap = client._imap
        name = encode_utf7(folder).replace(b"\\", b"\\\\").replace(b'"', b'\\"')
        status, data = imap.status(b'"' + name + b'"', f"({' '.join(what)})")
        if status != "OK":
            raise imaplib.IMAP4.error("STATUS")
        answers = []
        # One response is its (line, literal) tuples and then one plain line.
        response: list[Any] = []
        for item in data:
            if item is None:
                continue
            response.append(item)
            if isinstance(item, tuple):
                continue
            parsed = parse_response(response)
            if len(parsed) != 2 or not isinstance(parsed[1], tuple):
                raise ProtocolError("STATUS")
            mailbox = parsed[0]
            if isinstance(mailbox, int) or mailbox is None:
                # A digit or NIL atom is not parsed to bytes. The line is not split again:
                # the lexer also ends an atom at "(".
                mailbox = b"NIL" if mailbox is None else b"%d" % mailbox
            if not isinstance(mailbox, bytes):
                raise ProtocolError("STATUS")
            answers.append((mailbox, parsed[1]))
            response = []
        if response:
            raise ProtocolError("STATUS")
        return answers

    def examine(self, folder: str) -> Any:
        """EXAMINE: never SELECT."""
        return self._run(None, lambda c: c.select_folder(folder, readonly=True))

    def search(self, criteria: list[Any], charset: str | None = None) -> Any:
        """``criteria`` is always a list, never a raw string (T-09)."""
        self._criteria(criteria)
        return self._run(None, lambda c: c.search(criteria, charset))

    def sort(self, sort_criteria: list[str], criteria: list[Any], charset: str = "UTF-8") -> Any:
        self._criteria(criteria)
        return self._run(None, lambda c: self._sorted(c, sort_criteria, criteria, charset))

    def _sorted(
        self, client: Any, sort_criteria: list[str], criteria: list[Any], charset: str
    ) -> Any:
        try:
            return client.sort(sort_criteria, criteria, charset)
        except AttributeError:
            # A server that answers OK without a SORT line (no match): imapclient splits None.
            if self._imap.last_completion == "OK":
                return []
            raise

    def thread(self, algorithm: str, criteria: list[Any], charset: str = "UTF-8") -> Any:
        self._criteria(criteria)
        return self._run(None, lambda c: c.thread(algorithm, criteria, charset))

    def fetch(self, messages: Any, data: list[str], *, caps: CommandCaps) -> Any:
        """The caller sets the caps (A§2.2): see ``caps.fetch_caps``."""
        return self._run(caps, lambda c: c.fetch(messages, data))

    @staticmethod
    def _criteria(criteria: object) -> None:
        if not isinstance(criteria, list):
            raise TypeError("criteria must be a list")

    def _run(self, caps: CommandCaps | None, call: Callable[[Any], T], *, login: bool = False) -> T:
        imap = self._imap
        if login:
            self.login_sent = False
        if self._expired:
            raise DeadlineExceeded
        if imap.discarded:
            raise ReadOnlyViolation("session_discarded")
        imap.arm_caps(caps or default_caps(self._limits))
        sent = imap.commands_started
        try:
            return call(self._client)
        except Exception as exc:
            started = imap.commands_started > sent
            if login:
                self.login_sent = started
            try:
                failure = self._classify(exc, login=login, sent=started)
            except BaseException:
                self.close()
                raise
            finally:
                # The finished library frames still hold the credentials passed to them.
                _clear_frames(exc)
        except BaseException as exc:
            _clear_frames(exc)
            self.close()
            raise
        if not self._keeps(failure):
            self.close()
        try:
            raise failure
        finally:
            del failure

    @staticmethod
    def _keeps(failure: SessionError) -> bool:
        if isinstance(failure, CommandRejected):
            return True
        return isinstance(failure, ServerError) and failure.session_usable

    def _classify(self, exc: Exception, *, login: bool, sent: bool) -> SessionError:
        imap = self._imap
        completion = imap.last_completion
        if self._expired:
            return DeadlineExceeded()
        if isinstance(exc, SessionError):
            return exc.scrubbed()
        if isinstance(exc, TimeoutError) or imap.timed_out:
            return SessionTimeout()
        rejected = (
            sent
            and isinstance(exc, IMAPClientError | imaplib.IMAP4.error)
            and completion in ("NO", "BAD")
        )
        if rejected and login:
            return LoginRejected()
        if rejected:
            return CommandRejected("NO" if completion == "NO" else "BAD")
        if imap.connection_lost or isinstance(exc, OSError):
            return ConnectionDropped()
        aborted = isinstance(exc, imaplib.IMAP4.abort | IMAPClientAbortError)
        # Only a failure after the tagged completion was read leaves nothing of the response
        # unread; before it, the rest of the response would be taken for the next command's.
        # imapclient's parser recurses on nested lists: a deep BODYSTRUCTURE raises RecursionError
        # after the whole response was read, which leaves the session as it was.
        kept = (not sent and not aborted) or (
            isinstance(exc, ProtocolError | RecursionError) and completion is not None
        )
        return ServerError(session_usable=kept)


class ReadOnlySession(GuardedSession):
    """The session of a read connection: the read-only policy, nothing added."""
