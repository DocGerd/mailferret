"""One account's session: the per-call lock, the `L-13` deadline and the reconnect rules (A§2.2).

Only a dropped connection is re-opened, once per call and never in the login phase. A breach,
a guard or liveness failure, an `L-11`/`L-12` timeout and the `L-13` shutdown fail the call
with no further connection attempt. The deadline mark and the check before a socket is opened
share one lock, and a connect in progress is shut down through its ``ConnectHandle``, so the
deadline holds from the TLS handshake on. DNS and the TCP connect before the first socket exists
cannot be interrupted: a socket they open after the deadline is closed unused, nothing sent.

A session unused for `L-44` is closed by a daemon timer, which sends LOGOUT first. A call that
finds the session idle closes its socket without sending anything. The timer takes the call lock
without waiting, so it never races a running command; the call re-arms it when it ends. The next
call is a fresh connect and login.
"""

from __future__ import annotations

import functools
import logging
import threading
import time
from collections.abc import Callable
from typing import Final, Protocol, TypeVar

from mailferret.imap.errors import (
    AccountBusy,
    ConnectionDropped,
    DeadlineExceeded,
    ServerError,
    SessionError,
)
from mailferret.imap.handle import ConnectHandle
from mailferret.imap.session import ReadOnlySession
from mailferret.limits import Limits
from mailferret.logging import event, get_logger

T = TypeVar("T")
_LOG: Final = get_logger("imap")
_BUSY_SLICE_SECONDS: Final = 0.25


class IdleTimer(Protocol):
    def start(self) -> None: ...

    def cancel(self) -> None: ...


TimerFactory = Callable[[float, Callable[[], None]], IdleTimer]


def _daemon_timer(interval: float, function: Callable[[], None]) -> IdleTimer:
    timer = threading.Timer(interval, function)
    timer.daemon = True
    return timer


class AccountSession:
    """``connect`` opens an unauthenticated session; ``authenticate`` logs it in (D3)."""

    def __init__(
        self,
        connect: Callable[[ConnectHandle], ReadOnlySession],
        authenticate: Callable[[ReadOnlySession], None],
        limits: Limits,
        *,
        clock: Callable[[], float] = time.monotonic,
        timer_factory: TimerFactory = _daemon_timer,
    ) -> None:
        self._clock = clock
        self._timer_factory = timer_factory
        self._idle_timer: IdleTimer | None = None
        self._idle_token = 0
        self._idle_since: float | None = None
        self._closing: ReadOnlySession | None = None
        self._connect = connect
        self._authenticate = authenticate
        self._limits = limits
        self._call = threading.Lock()
        self._state = threading.Lock()
        self._session: ReadOnlySession | None = None
        self._expired = False
        self._token = 0
        self._active = False
        self._connecting: ConnectHandle | None = None

    def call(
        self, fn: Callable[[ReadOnlySession], T], *, remaining: Callable[[], float] | None = None
    ) -> T:
        """Run ``fn`` on the live session; a drop is re-opened once, nothing else is.

        `L-13` runs from here, so time spent queued for the lock is not given twice. A worker
        cannot be cancelled: one that runs past its deadline keeps the lock until it ends, and
        every call meanwhile fails fast with ``AccountBusy``.

        ``remaining`` is read once at the start: the seconds an earlier clock (the server's) has
        left, so time spent waiting for a worker thread is not given twice. A budget already spent
        fails the call before the lock or the session is touched.
        """
        budget = self._limits.tool_deadline_seconds if remaining is None else remaining()
        if budget <= 0:
            raise DeadlineExceeded
        deadline = time.monotonic() + budget
        self._lock_within(deadline)
        try:
            self._disarm_idle()
            self._close_if_idle(logout=False)
            left = deadline - time.monotonic()
            if left <= 0:
                raise DeadlineExceeded
            token = self._begin()
            timer = threading.Timer(left, self.expire, [token])
            timer.daemon = True
            timer.start()
            try:
                return self._attempts(fn)
            finally:
                timer.cancel()
                self._end()
        finally:
            try:
                self._arm_idle()
            finally:
                self._call.release()

    def _lock_within(self, deadline: float) -> None:
        """Take the call lock in slices, so a holder that overran fails the queue fast."""
        while True:
            if self._overran():
                raise AccountBusy
            remaining = deadline - time.monotonic()
            if self._call.acquire(timeout=max(0.0, min(_BUSY_SLICE_SECONDS, remaining))):
                return
            if remaining <= _BUSY_SLICE_SECONDS:
                raise DeadlineExceeded

    def _overran(self) -> bool:
        with self._state:
            return self._active and self._expired

    def expire(self, token: int | None = None) -> None:
        """The `L-13` deadline: mark first, then shut down the session or the connect."""
        with self._state:
            if not self._active or (token is not None and token != self._token):
                return
            self._expired = True
            session = self._session
            connecting = self._connecting
        if session is not None:
            session.expire()
        if connecting is not None:
            connecting.shutdown()

    def close(self) -> None:
        self._disarm_idle()
        with self._state:
            session, self._session = self._session, None
            self._idle_since = None
            closing = self._closing
        if closing is not None:
            closing.expire()
        if session is not None:
            session.close()

    def _disarm_idle(self) -> None:
        with self._state:
            self._idle_token += 1
            timer, self._idle_timer = self._idle_timer, None
        if timer is not None:
            timer.cancel()

    def _arm_idle(self) -> None:
        """Called with the call lock held, after every call; a failure leaves the clock check."""
        try:
            with self._state:
                if self._session is None:
                    return
                self._idle_since = self._clock()
                self._idle_token += 1
                timer = self._timer_factory(
                    self._limits.idle_timeout_seconds,
                    functools.partial(self._idle, self._idle_token),
                )
                self._idle_timer = timer
            timer.start()
        except Exception:
            event(_LOG, logging.WARNING, "idle_timer_failed")

    def _idle(self, token: int) -> None:
        """The idle timer: a call in progress or since arming makes it a no-op."""
        if not self._call.acquire(blocking=False):
            return
        try:
            with self._state:
                if token != self._idle_token:
                    return
            self._close_if_idle(logout=True)
        finally:
            self._call.release()

    def _close_if_idle(self, *, logout: bool) -> None:
        """Close a session idle for `L-44`.

        ``logout`` only from the timer: inside ``call`` the socket is closed without any I/O, so
        nothing runs outside `L-13`. The LOGOUT is bounded by `L-12` (and `L-13`), and ``close``
        reaches it through ``_closing``.
        """
        with self._state:
            since = self._idle_since
            session = self._session
            if (
                session is None
                or since is None
                or self._clock() - since < self._limits.idle_timeout_seconds
            ):
                return
            self._session = None
            self._idle_since = None
            if logout:
                self._closing = session
        if not logout:
            session.close()
            event(_LOG, logging.INFO, "idle_closed")
            return
        bound: IdleTimer | None = None
        try:
            bound = self._timer_factory(
                min(self._limits.imap_read_seconds, self._limits.tool_deadline_seconds),
                session.expire,
            )
            bound.start()
            session.logout()
        except Exception:
            event(_LOG, logging.WARNING, "idle_logout_failed")
        else:
            event(_LOG, logging.INFO, "idle_closed")
        finally:
            if bound is not None:
                bound.cancel()
            with self._state:
                self._closing = None
            session.close()

    def _begin(self) -> int:
        with self._state:
            self._token += 1
            self._expired = False
            self._active = True
            return self._token

    def _end(self) -> None:
        with self._state:
            self._active = False

    def _attempts(self, fn: Callable[[ReadOnlySession], T]) -> T:
        failure = ConnectionDropped()
        for _ in range(2):
            session = self._acquire()
            try:
                result = fn(session)
            except ConnectionDropped as exc:
                failure = exc
            except SessionError:
                self._release(session)
                raise
            except BaseException:
                if self._lapsed(session):
                    raise DeadlineExceeded from None
                raise
            else:
                if self._lapsed(session):
                    raise DeadlineExceeded
                return result
            self._release(session)
        raise failure

    def _lapsed(self, session: ReadOnlySession) -> bool:
        """After the deadline mark: drop the session, so a late worker keeps nothing."""
        with self._state:
            if not self._expired:
                return False
            if self._session is session:
                self._session = None
                self._idle_since = None
        session.close()
        return True

    def _acquire(self) -> ReadOnlySession:
        with self._state:
            if self._expired:
                raise DeadlineExceeded
            session = self._session
            if session is not None and session.usable:
                return session
            self._session = None
            handle = ConnectHandle()
            self._connecting = handle
        try:
            session = self._connect(handle)
        except BaseException:
            if self._finish_connect(handle, None):
                raise DeadlineExceeded from None
            raise
        if self._finish_connect(handle, session):
            session.close()
            raise DeadlineExceeded
        return self._login(session)

    def _finish_connect(self, handle: ConnectHandle, session: ReadOnlySession | None) -> bool:
        """Publish the session unless the mark is set, under the lock ``expire`` reads both by."""
        with self._state:
            self._connecting = None
            expired = self._expired
            if session is not None and not expired:
                self._session = session
        handle.release()
        return expired

    def _login(self, session: ReadOnlySession) -> ReadOnlySession:
        failure: SessionError | None = None
        try:
            self._authenticate(session)
        except ConnectionDropped:
            failure = ServerError(session_usable=False)
        except BaseException:
            self._discard(session)
            raise
        if failure is not None:
            self._discard(session)
            raise failure
        return session

    def _discard(self, session: ReadOnlySession) -> None:
        """A session whose login failed is never reused, even when its socket still works."""
        with self._state:
            if self._session is session:
                self._session = None
                self._idle_since = None
        session.close()

    def _release(self, session: ReadOnlySession) -> None:
        """Drop ``session`` from the cache unless it survived its failure."""
        if session.usable:
            return
        with self._state:
            if self._session is session:
                self._session = None
        session.close()
