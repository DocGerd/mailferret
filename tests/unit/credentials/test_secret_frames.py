"""T-02: a ``get`` that fails after the secret was read leaves it in no traceback frame."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from mailferret import credentials as credentials_package
from mailferret.credentials import (
    CommandBackend,
    CredentialRejected,
    EntryKey,
    KeyringBackend,
)
from mailferret.credentials.bindings import write_binding
from mailferret.credentials.secret import accept_registered
from mailferret.limits import Limits
from tests.unit.credentials.helpers import py
from tests.unit.imap.support import frames_under, holds_secret

KEY = EntryKey("work", "user", "imap.example.com")
SECRET = "pw-CANARY-7f3a"  # noqa: S105  # pii-check: ignore
_ROOT = Path(credentials_package.__file__).parent


class _Interrupt(BaseException):
    pass


def _refuse(secret: str, login: str) -> None:
    raise _Interrupt


def _command(tmp_path: Path, output: bytes) -> CommandBackend:
    data = tmp_path / "data"
    data.mkdir()
    write_binding(data, KEY)
    store = tmp_path / "store"
    store.write_bytes(output)
    return CommandBackend(
        data,
        py(f"import sys; sys.stdout.buffer.write(open({str(store)!r}, 'rb').read())"),
        limits=Limits(credential_command_seconds=10),
    )


def _keyring(tmp_path: Path, output: bytes, monkeypatch: pytest.MonkeyPatch) -> KeyringBackend:
    def run(self: KeyringBackend, op: str, key: EntryKey | None, secret: Any = None) -> bytes:
        return output

    monkeypatch.setattr(KeyringBackend, "_run", run)
    return KeyringBackend(tmp_path / "data")


Make = Callable[[Path, bytes, pytest.MonkeyPatch], Any]
_BACKENDS: list[tuple[str, Make]] = [
    ("command", lambda tmp_path, output, _: _command(tmp_path, output)),
    ("keyring", _keyring),
]


def _assert_no_frame_holds(err: BaseException, *names: str) -> None:
    frames = frames_under(err, _ROOT)
    assert set(names) <= {frame.f_code.co_name for frame in frames}
    for frame in frames:
        leaked = [
            name for name, value in frame.f_locals.items() if holds_secret(value, SECRET, KEY.login)
        ]
        assert not leaked, (frame.f_code.co_name, leaked)


@pytest.mark.parametrize("make", [make for _, make in _BACKENDS], ids=[n for n, _ in _BACKENDS])
def test_a_get_cut_short_by_registration_leaves_the_secret_in_no_frame(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, make: Make
) -> None:
    backend = make(tmp_path, f"{SECRET}\n".encode(), monkeypatch)
    monkeypatch.setattr("mailferret.credentials.secret.register_secret", _refuse)
    with pytest.raises(_Interrupt) as err:
        backend.get(KEY)
    _assert_no_frame_holds(err.value, "get", "accept_registered", "_register")


@pytest.mark.parametrize("make", [make for _, make in _BACKENDS], ids=[n for n, _ in _BACKENDS])
def test_a_rejected_output_leaves_the_raw_bytes_in_no_frame(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, make: Make
) -> None:
    backend = make(tmp_path, f"{SECRET}\0tail\n".encode(), monkeypatch)
    with pytest.raises(CredentialRejected) as err:
        backend.get(KEY)
    _assert_no_frame_holds(err.value, "get", "accept_registered", "accept_output")


def test_a_registered_secret_is_returned_whole(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "mailferret.credentials.secret.register_secret", lambda s, login: seen.append((s, login))
    )
    assert accept_registered(f"{SECRET}\n".encode(), KEY.login).reveal() == SECRET
    assert seen == [(SECRET, KEY.login)]
