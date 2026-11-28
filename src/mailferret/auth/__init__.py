"""Authentication (A§2): the ``Authenticator`` protocol, ``PasswordAuth`` and the markers (T-16)."""

from mailferret.auth.errors import (
    AttemptNotRecorded,
    AuthError,
    AuthFailed,
    AuthFailedReason,
    LoginPaused,
)
from mailferret.auth.markers import Attempt, AuthMarkers, attempt_path, marker_path, rejection_path
from mailferret.auth.password import PasswordAuth
from mailferret.auth.protocol import Authenticator, guard_connect

__all__ = [
    "Attempt",
    "AttemptNotRecorded",
    "AuthError",
    "AuthFailed",
    "AuthFailedReason",
    "AuthMarkers",
    "Authenticator",
    "LoginPaused",
    "PasswordAuth",
    "attempt_path",
    "guard_connect",
    "marker_path",
    "rejection_path",
]
