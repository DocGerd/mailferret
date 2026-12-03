"""Typed credential errors with fixed text: no argument can carry a secret (T-02, T-03)."""

from __future__ import annotations

from enum import Enum


class Cause(Enum):
    """The only reasons an error may name. Values are fixed text: never built from a child's
    output, argv, env, a path or an exception."""

    COMMAND_NOT_FOUND = "the command was not found"
    COMMAND_NOT_EXECUTABLE = "the command is not executable"
    COMMAND_NOT_STARTED = "the command could not be started"
    COMMAND_NOT_ABSOLUTE = "the command is not an absolute path"
    COMMAND_ENV_REFUSED = "the configured command environment is not allowed"
    DATA_DIR = "the data directory cannot be created"
    READ_ONLY = "the backend is read-only"
    COMMAND_FAILED = "the command failed"
    EXIT_STATUS = "the command exited with status {status}"
    SIGNAL = "the command was killed by signal {status}"
    BUS_UNSET = "DBUS_SESSION_BUS_ADDRESS is unset"
    BUS_NO_UNIX_ENTRY = "DBUS_SESSION_BUS_ADDRESS has no usable `unix:` entry"
    BUS_SOCKET_MISSING = "the socket named in DBUS_SESSION_BUS_ADDRESS does not exist"
    NO_KEYRING = "no usable keyring backend is available"
    KEYRING_UNLISTED = (
        "the active keyring backend is not on the supported list; "
        'use the `command` credential source (`credential_backend = "command"`)'
    )
    PROBE_FAILED = "the keyring probe failed"


_NUMBERED = {Cause.EXIT_STATUS: (0, 0xFFFFFFFF), Cause.SIGNAL: (1, 255)}


def _cause_text(cause: Cause, exit_status: int | None) -> str:
    bounds = _NUMBERED.get(cause)
    if bounds is None:
        return cause.value
    if exit_status is None:
        return Cause.COMMAND_FAILED.value
    low, high = bounds
    if type(exit_status) is not int:
        raise TypeError("exit_status is an int")
    return cause.value.format(status=min(max(exit_status, low), high))


class CredentialError(Exception):
    code = "error"
    message = "credential lookup failed"
    _cause_format: str | None = None

    def __init__(self, cause: Cause | None = None, *, exit_status: int | None = None) -> None:
        if cause is not None and not isinstance(cause, Cause):
            raise TypeError("a cause is a Cause member, never free text")
        self._cause_text: str | None = None
        if cause is not None and self._cause_format is not None:
            self._cause_text = _cause_text(cause, exit_status)
            self.message = self._cause_format.format(cause=self._cause_text)
        super().__init__(self.message)

    @property
    def cause_text(self) -> str | None:
        return self._cause_text

    def __str__(self) -> str:
        return self.message


class CredentialBackendUnavailable(CredentialError):
    code = "backend_unavailable"
    message = "credential backend unavailable; run `mailferret doctor`"
    _cause_format = "credential backend unavailable: {cause}; run `mailferret doctor`"


class CredentialNotFound(CredentialError):
    code = "not_found"
    message = "no credential stored for this account"


class CredentialLocked(CredentialError):
    code = "locked"
    message = "credential store is locked"


class CredentialTimeout(CredentialError):
    code = "timeout"
    message = "credential backend timed out"


class CredentialLimitExceeded(CredentialError):
    code = "limit_exceeded"
    message = "credential backend output exceeded L-22"


class CredentialRejected(CredentialError):
    code = "error"
    message = "credential refused by the secret rule"


class CredentialBackendError(CredentialError):
    code = "error"
    message = "credential backend failed"
    _cause_format: str | None = "credential backend failed: {cause}"


class CredentialSigningFailed(CredentialBackendError):
    _cause_format = None
    message = (
        "pass could not commit to the store (for example signing failed); unlock your GPG agent "
        "(decrypt an entry once in a terminal) or fix your git signing setup"
    )


class CredentialWriteTimeout(CredentialTimeout):
    message = (
        "credential backend timed out; if your store signs commits, unlock your GPG agent "
        "(decrypt an entry once in a terminal) and retry"
    )
