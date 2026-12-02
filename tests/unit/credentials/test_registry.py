"""Backend choice from primitives (A§4): unknown or inconsistent input fails closed."""

from __future__ import annotations

from pathlib import Path

import pytest

from mailferret.credentials import CommandBackend
from mailferret.credentials.keyring_backend import KeyringBackend
from mailferret.credentials.memory import MemoryBackend
from mailferret.credentials.registry import BackendSelectionError, read_only, select_backend
from mailferret.limits import Limits

LIMITS = Limits()


def test_keyring_kind(tmp_path: Path) -> None:
    assert isinstance(select_backend("keyring", tmp_path, LIMITS), KeyringBackend)


def test_command_kind(tmp_path: Path) -> None:
    backend = select_backend(
        "command", tmp_path, LIMITS, get=["/bin/get"], set_=["/bin/set"], env={"GNUPGHOME": "/x"}
    )
    assert isinstance(backend, CommandBackend)


def test_command_kind_needs_a_get_argv(tmp_path: Path) -> None:
    for get in (None, []):
        with pytest.raises(BackendSelectionError):
            select_backend("command", tmp_path, LIMITS, get=get)


@pytest.mark.parametrize(
    "extra", [{"get": ["/bin/get"]}, {"set_": ["/bin/set"]}, {"env": {"GNUPGHOME": "/x"}}]
)
def test_keyring_kind_refuses_command_fields(tmp_path: Path, extra: dict[str, object]) -> None:
    with pytest.raises(BackendSelectionError):
        select_backend("keyring", tmp_path, LIMITS, **extra)  # type: ignore[arg-type]


def test_unknown_kind(tmp_path: Path) -> None:
    with pytest.raises(BackendSelectionError):
        select_backend("env", tmp_path, LIMITS, get=["/bin/get"])


def test_credentials_does_not_import_config() -> None:
    import subprocess
    import sys

    code = (
        "import sys, mailferret.credentials.registry;"
        "sys.exit(any(m.startswith('mailferret.config') for m in sys.modules))"
    )
    assert (
        subprocess.run(  # noqa: S603
            [sys.executable, "-I", "-c", code], check=False
        ).returncode
        == 0
    )


def test_read_only_keeps_the_known_backends_and_refuses_any_other(tmp_path: Path) -> None:
    command = select_backend("command", tmp_path, LIMITS, get=["/bin/get"])
    assert isinstance(read_only(command), CommandBackend)
    assert isinstance(read_only(select_backend("keyring", tmp_path, LIMITS)), KeyringBackend)
    memory = MemoryBackend()
    assert read_only(memory) is memory

    class Foreign:
        pass

    with pytest.raises(BackendSelectionError):
        read_only(Foreign())  # type: ignore[arg-type]
