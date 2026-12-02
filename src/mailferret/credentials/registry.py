"""The credential backends, chosen from primitives (A§4). No entry points: nothing installed can
add a backend."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path

from mailferret.credentials.command_backend import CommandBackend
from mailferret.credentials.keyring_backend import KeyringBackend
from mailferret.credentials.memory import MemoryBackend
from mailferret.credentials.protocol import CredentialBackend
from mailferret.limits import Limits


class BackendSelectionError(ValueError):
    """Unknown backend kind or command fields that do not fit the kind."""


def select_backend(
    kind: str,
    data_dir: Path,
    limits: Limits,
    *,
    get: Sequence[str] | None = None,
    set_: Sequence[str] | None = None,
    env: Mapping[str, str] | None = None,
) -> CredentialBackend:
    if kind == "keyring":
        if get is not None or set_ is not None or env:
            raise BackendSelectionError("the keyring backend takes no command")
        return KeyringBackend(data_dir, limits)
    if kind == "command":
        if not get:
            raise BackendSelectionError("the command backend needs a get command")
        return CommandBackend(data_dir, get, set_, env=env, limits=limits)
    raise BackendSelectionError("unknown credential backend")


def read_only(backend: CredentialBackend) -> CredentialBackend:
    """``backend`` that never creates the data directory; any other type is refused."""
    if isinstance(backend, CommandBackend | KeyringBackend | MemoryBackend):
        return backend.read_only()
    raise BackendSelectionError("unknown credential backend")
