"""Parent side of the keyring probe, shared by ``serve``, ``doctor`` and ``auth set`` (A§2.1).

No process calls ``keyring`` in-process; this module only runs the bus-address pre-check
and starts the probe under ``L-27``.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from mailferret.credentials import probe_protocol as proto
from mailferret.credentials.dbus import check_bus_address
from mailferret.credentials.errors import (
    Cause,
    CredentialBackendError,
    CredentialBackendUnavailable,
    CredentialError,
    CredentialLimitExceeded,
    CredentialLocked,
    CredentialNotFound,
    CredentialTimeout,
)
from mailferret.credentials.process import minimal_env, process_cwd, run_bounded
from mailferret.credentials.protocol import EntryKey
from mailferret.credentials.secret import Secret, validate_new_secret
from mailferret.limits import BACKEND_NAME_CHARS, Limits
from mailferret.subproc import isolated_module_argv

ProbeStatus = Literal[
    "ok", "not_found", "unavailable", "locked", "timeout", "limit_exceeded", "error"
]

PROBE_ARGV: tuple[str, ...] = tuple(isolated_module_argv("mailferret.credentials.keyring_probe"))
BUS_VAR = "DBUS_SESSION_BUS_ADDRESS"
_PROBE_ONLY_VARS = ("PYTHON_KEYRING_BACKEND",)
_SESSION_VARS = ("XDG_RUNTIME_DIR",)

_EXIT_STATUS: dict[int, ProbeStatus] = {
    proto.OK: "ok",
    proto.NOT_FOUND: "not_found",
    proto.UNAVAILABLE: "unavailable",
    proto.LOCKED: "locked",
}

_BUS_CAUSES: dict[str, Cause] = {
    "unset": Cause.BUS_UNSET,
    "refused": Cause.BUS_NO_UNIX_ENTRY,
    "missing_path": Cause.BUS_SOCKET_MISSING,
}

_REASONS = frozenset({"fail", "null", "plaintext", "chainer_empty", "unlisted"})

_ERRORS: dict[str, type[CredentialError]] = {
    "not_found": CredentialNotFound,
    "unavailable": CredentialBackendUnavailable,
    "locked": CredentialLocked,
    "timeout": CredentialTimeout,
    "limit_exceeded": CredentialLimitExceeded,
    "error": CredentialBackendError,
}


@dataclass(frozen=True)
class ProbeOutcome:
    status: ProbeStatus
    bus: str | None = None
    # May hold the secret (``get``): hidden from repr.
    stdout: bytes = field(default=b"", repr=False)

    def raise_for_status(self) -> None:
        if self.status == "unavailable":
            if parse_reason(self.stdout) == "unlisted":
                raise CredentialBackendUnavailable(Cause.KEYRING_UNLISTED)
            raise CredentialBackendUnavailable(_BUS_CAUSES.get(self.bus or "", Cause.NO_KEYRING))
        if self.status == "error":
            raise CredentialBackendError(Cause.PROBE_FAILED)
        if self.status != "ok":
            raise _ERRORS[self.status]


def probe_env(environ: Mapping[str, str], bus_address: str | None) -> dict[str, str]:
    """Minimal env; the keyring backend selector goes to the probe only."""
    names = (*_SESSION_VARS, *_PROBE_ONLY_VARS)
    env = minimal_env(environ, names=names)
    if bus_address:
        env[BUS_VAR] = bus_address
    return env


_READ_OPS = frozenset({"get", "describe"})


def run_probe(
    op: str,
    key: EntryKey | None,
    *,
    data_dir: Path,
    limits: Limits,
    environ: Mapping[str, str] | None = None,
    secret: Secret | None = None,
    argv: Sequence[str] = PROBE_ARGV,
    platform: str | None = None,
    create_data_dir: bool = True,
) -> ProbeOutcome:
    if not create_data_dir and op not in _READ_OPS:
        raise CredentialBackendError(Cause.READ_ONLY) from None
    env_in = os.environ if environ is None else environ
    stdin_data: bytes | None = None
    if op == "set":
        if secret is None:
            raise CredentialBackendError from None
        stdin_data = (
            validate_new_secret(secret, limits.credential_command_output_bytes).reveal().encode()
        )
    bus_status: str | None = None
    bus_address: str | None = None
    if (platform or sys.platform).startswith("linux"):
        check = check_bus_address(env_in.get(BUS_VAR))
        bus_status = check.status
        if not check.usable:
            return ProbeOutcome("unavailable", bus_status)
        bus_address = check.address
    cwd = process_cwd(data_dir, create=create_data_dir)
    command = [*argv, op] if key is None else [*argv, op, key.service, key.username]
    result = run_bounded(
        command,
        env=probe_env(env_in, bus_address),
        cwd=cwd,
        deadline=limits.keyring_probe_seconds,
        stdout_cap=limits.credential_command_output_bytes,
        stderr_cap=limits.credential_stderr_bytes,
        stdin_data=stdin_data,
    )
    if result.status != "exited":
        return ProbeOutcome(result.status, bus_status)
    status = _EXIT_STATUS.get(result.returncode if result.returncode is not None else -1, "error")
    return ProbeOutcome(status, bus_status, result.stdout)


def parse_description(stdout: bytes) -> tuple[str | None, bool]:
    """Backend class name and whether it is usable, from a ``describe`` result."""
    try:
        body = json.loads(stdout.decode("ascii"))
        backend = body.get("backend")
        secure = body.get("secure")
    except (ValueError, AttributeError):
        return None, False
    name = backend if isinstance(backend, str) and len(backend) <= BACKEND_NAME_CHARS else None
    return name, secure is True


def parse_reason(stdout: bytes) -> str | None:
    """The classifier's refusal reason from a ``describe`` result, only if it is a known one."""
    try:
        reason = json.loads(stdout.decode("ascii")).get("reason")
    except (ValueError, AttributeError):
        return None
    return reason if isinstance(reason, str) and reason in _REASONS else None
