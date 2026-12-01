"""Typed credential errors with fixed text: no argument can carry a secret (T-02, T-03)."""

from __future__ import annotations


class CredentialError(Exception):
    code = "error"
    message = "credential lookup failed"

    def __init__(self) -> None:
        super().__init__(self.message)

    def __str__(self) -> str:
        return self.message


class CredentialBackendUnavailable(CredentialError):
    code = "backend_unavailable"
    message = "credential backend unavailable; run `mailferret doctor`"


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


class CredentialSigningFailed(CredentialBackendError):
    message = (
        "pass could not commit to the store (for example signing failed); unlock your GPG agent "
        "(decrypt an entry once in a terminal) or fix your git signing setup"
    )


class CredentialWriteTimeout(CredentialTimeout):
    message = (
        "credential backend timed out; if your store signs commits, unlock your GPG agent "
        "(decrypt an entry once in a terminal) and retry"
    )
