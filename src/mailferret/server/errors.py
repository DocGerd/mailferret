"""Tool errors: a typed code and a fixed text, never mail-derived (A§2.3, T-04, T-21).

Failures are returned as ``is_error`` results, not raised as ``ToolError``: the SDK prefixes a
raised text with the tool name, and the code must lead.
"""

from __future__ import annotations

import logging
from typing import Final, Literal

from mcp.types import CallToolResult, TextContent

from mailferret.auth import AuthError
from mailferret.config import ConfigError
from mailferret.credentials import (
    CredentialBackendUnavailable,
    CredentialError,
    CredentialLimitExceeded,
    CredentialLocked,
    CredentialNotFound,
    CredentialTimeout,
)
from mailferret.imap import ConnectError, SessionError
from mailferret.logging import event, get_logger
from mailferret.query import QueryError
from mailferret.server.result import ResponseTooLargeError

ErrorCode = Literal[
    "not_configured",
    "not_found",
    "invalid_input",
    "limit_exceeded",
    "auth_failed",
    "backend_unavailable",
    "timeout",
    "server_error",
    "approval_required",
    "proposal_invalid",
    "state_changed",
    "refused",
]

_LOG: Final = get_logger("server")
_NEVER_PASTE: Final = "Never paste a password into the chat."


def not_configured(core: str) -> str:
    """The one place a ``not_configured`` text is made, so each says never to paste a password."""
    return f"{core} {_NEVER_PASTE}"


def terminal(command: str) -> str:
    """``command`` in both launch forms: through ``uvx`` or installed as a tool."""
    return f"`uvx mailferret {command}` (`mailferret {command}` if installed as a tool)"


NO_ACCOUNTS: Final = not_configured(
    f"No account is configured. In a terminal on the machine where the client runs, run "
    f"{terminal('setup')}, then `mailferret auth set <account>`."
)
BAD_CONFIG: Final = not_configured(
    f"The config is invalid; in a terminal run {terminal('doctor')}."
)
_TLS_VERIFY: Final = (
    "the server certificate was not accepted; for a private CA set `ca_file` on the account "
    f"(verification cannot be turned off); in a terminal run {terminal('doctor')}"
)


def auth_failed(core: str) -> str:
    """An ``auth_failed`` text: commands it names run in a terminal, and no secret is pasted."""
    where = " Run commands in a terminal, never in the chat." if "`mailferret" in core else ""
    return f"{core}.{where} {_NEVER_PASTE}"


def no_secret(account: str) -> str:
    return not_configured(
        f"Account {account} has no stored secret. In a terminal run "
        f"`mailferret auth set {account}`."
    )


def broken_account(account: str) -> str:
    return not_configured(
        f"Account {account} is misconfigured. In a terminal run {terminal('doctor')}."
    )


class ToolFailure(Exception):
    """``text`` is fixed or config-derived; ``code`` leads the text the model reads."""

    def __init__(self, code: ErrorCode, text: str) -> None:
        super().__init__(text)
        self.code: ErrorCode = code
        self.text = text


def failure_from(exc: BaseException, account: str | None = None) -> ToolFailure:
    """Map any failure to a fresh ``ToolFailure``; call it outside the handler."""
    if isinstance(exc, ToolFailure):
        return exc
    if isinstance(exc, QueryError):
        return ToolFailure(exc.code, str(exc))
    if isinstance(exc, CredentialNotFound):
        return ToolFailure("not_configured", no_secret(account or "<account>"))
    if isinstance(exc, CredentialBackendUnavailable | CredentialLocked):
        return ToolFailure("backend_unavailable", exc.message)
    if isinstance(exc, CredentialTimeout):
        return ToolFailure("timeout", exc.message)
    if isinstance(exc, CredentialLimitExceeded):
        return ToolFailure("limit_exceeded", exc.message)
    if isinstance(exc, CredentialError):
        return ToolFailure("server_error", exc.message)
    if isinstance(exc, AuthError):
        if exc.code != "auth_failed":
            return ToolFailure("server_error", str(exc))
        return ToolFailure("auth_failed", auth_failed(str(exc)))
    if isinstance(exc, ConnectError) and exc.code == "tls_verify_failed":
        return ToolFailure("server_error", _TLS_VERIFY)
    if isinstance(exc, ConnectError | SessionError):
        return ToolFailure(_session_code(exc.code), str(exc))
    if isinstance(exc, ResponseTooLargeError):
        return ToolFailure("limit_exceeded", "the response exceeds L-19 even without its text")
    if isinstance(exc, ConfigError):
        return ToolFailure("not_configured", BAD_CONFIG)
    return ToolFailure("server_error", "the tool failed unexpectedly")


def _session_code(code: str) -> ErrorCode:
    if code == "timeout":
        return "timeout"
    if code == "limit_exceeded":
        return "limit_exceeded"
    return "server_error"


def error_result(failure: ToolFailure, account: str | None = None) -> CallToolResult:
    """``account`` is a configured id the server resolved, never the caller's text (T-14)."""
    fields: dict[str, int | float | bool | str] = {}
    if account is not None:
        fields["account"] = account
    try:
        event(_LOG, logging.INFO, f"tool_{failure.code}", **fields)
    except (ValueError, TypeError):
        _LOG.info("tool_error")
    named = f" (account: {account})" if account is not None else ""
    return CallToolResult(
        content=[TextContent(type="text", text=f"[{failure.code}] {failure.text}{named}")],
        is_error=True,
    )
