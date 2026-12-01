"""``PasswordAuth``: LOGIN or AUTHENTICATE PLAIN from the post-TLS capabilities (A§2, T-02, T-16).

``LOGIN`` unless ``LOGINDISABLED``, else ``AUTHENTICATE PLAIN`` if advertised, else refused
before ``credentials/`` is touched. LOGIN carries the login as a bare atom and the secret as a
quoted string, both printable ASCII; anything else (non-ASCII, a space, a quote or backslash in
the login, a control character in the secret) takes PLAIN (UTF-8, RFC 4616) or is refused with a
fixed-text error. The failure outcome is read after the ``except`` block and the secret local is
cleared on every exit, so no exception holds it in its ``__context__`` or any traceback frame.
"""

from __future__ import annotations

import logging
from typing import Final

from mailferret.auth.errors import AuthFailed, LoginPaused
from mailferret.auth.markers import Attempt, AuthMarkers
from mailferret.credentials import (
    CredentialBackend,
    CredentialError,
    CredentialRejected,
    EntryKey,
)
from mailferret.imap import (
    Capabilities,
    LoginInputRefused,
    LoginRejected,
    ReadOnlySession,
    SessionError,
)
from mailferret.logging import authenticate_in_progress, event, get_logger, register_secret

_LOG: Final = get_logger("auth")
_NOT_ATOM: Final = frozenset('(){%*"\\]')
_FORBIDDEN: Final = frozenset("\r\n\0")


def _atom(login: str) -> bool:
    return bool(login) and all("!" <= c <= "~" and c not in _NOT_ATOM for c in login)


def _quotable(secret: str) -> bool:
    return all(" " <= c <= "~" for c in secret)


def _uses_login(login: str, secret: str) -> bool:
    return login.isascii() and secret.isascii() and _atom(login) and _quotable(secret)


def _note(code: str, account: EntryKey) -> None:
    try:
        event(_LOG, logging.WARNING, code, account=account.account_id)
    except (ValueError, TypeError):
        _LOG.warning(code)


class PasswordAuth:
    def __init__(self, markers: AuthMarkers) -> None:
        self._markers = markers

    def check(self, account: EntryKey) -> None:
        state = self._markers.blocked(account)
        if state == "rejected":
            raise AuthFailed("blocked", account.account_id)
        if state == "indeterminate":
            raise LoginPaused

    def authenticate(
        self, session: ReadOnlySession, account: EntryKey, backend: CredentialBackend
    ) -> None:
        self.check(account)
        caps = session.capabilities
        login = account.login
        if caps.logindisabled and not caps.auth_plain:
            raise AuthFailed("no_mechanism", account.account_id)
        if not caps.auth_plain and not (login.isascii() and _atom(login)):
            raise AuthFailed("needs_plain", account.account_id)
        attempt = self._markers.begin_attempt(account)
        try:
            self._send(session, account, backend, caps)
        except BaseException as exc:
            self._settle(session, attempt, exc)
            raise
        self._markers.end_attempt(attempt)
        session.refresh_capabilities()

    def _send(
        self,
        session: ReadOnlySession,
        account: EntryKey,
        backend: CredentialBackend,
        caps: Capabilities,
    ) -> None:
        login = account.login
        secret = backend.get(account)
        value = secret.reveal()
        del secret
        failure: SessionError | None = None
        try:
            plain = caps.logindisabled or not _uses_login(login, value)
            empty = not value or not _FORBIDDEN.isdisjoint(value)
            if empty:
                raise CredentialRejected
            if plain and not caps.auth_plain:
                raise AuthFailed("needs_plain", account.account_id)
            register_secret(value, login)
            with authenticate_in_progress():
                try:
                    if plain:
                        session.plain_login(login, value)
                    else:
                        session.login(login, value)
                except SessionError as exc:
                    failure = exc.with_traceback(None)
        finally:
            del value
        if isinstance(failure, LoginRejected):
            raise AuthFailed("rejected", account.account_id)
        if failure is not None:
            raise failure

    def _settle(self, session: ReadOnlySession, attempt: Attempt, exc: BaseException) -> None:
        """Turn the claimed attempt into what the outcome calls for; unknown outcomes keep it."""
        account = attempt.key
        if isinstance(exc, AuthFailed) and exc.reason == "rejected":
            if self._markers.record_rejected(account, attempt):
                self._markers.end_attempt(attempt)
            _note("auth_rejected", account)
        elif isinstance(exc, SessionError) and session.login_sent:
            if isinstance(exc, LoginInputRefused):
                self._markers.end_attempt(attempt)
            else:
                self._markers.restamp(attempt)
                _note("auth_indeterminate", account)
        elif isinstance(exc, SessionError | AuthFailed | CredentialError):
            self._markers.end_attempt(attempt)
