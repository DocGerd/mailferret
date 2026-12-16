"""T-02: a ``get`` that fails after the secret was read leaves it in no traceback frame."""

from __future__ import annotations

import gc
import traceback
import types
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from mailferret import credentials as credentials_package
from mailferret.credentials import (
    CommandBackend,
    CredentialError,
    CredentialRejected,
    EntryKey,
    KeyringBackend,
)
from mailferret.credentials.bindings import write_binding
from mailferret.credentials.secret import Secret, accept_registered
from mailferret.limits import Limits
from tests.unit.credentials.helpers import py
from tests.unit.imap.support import frames_under, holds_secret, live_run_frames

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


def _failing_command(tmp_path: Path, tail: str, limits: Limits) -> CommandBackend:
    data = tmp_path / "data"
    data.mkdir()
    write_binding(data, KEY)
    store = tmp_path / "store"
    store.write_text(SECRET)
    read = f"import sys; sys.stdout.write(open({str(store)!r}).read()); sys.stdout.flush(); "
    argv = py(read + tail)
    return CommandBackend(data, argv, set_argv=argv, limits=limits)


@pytest.mark.parametrize(
    ("tail", "limits"),
    [
        ("sys.exit(3)", Limits(credential_command_seconds=10)),
        ("import time; time.sleep(30)", Limits(credential_command_seconds=1)),
        ("pass", Limits(credential_command_output_bytes=4)),
    ],
    ids=["exit_status", "timeout", "limit_exceeded"],
)
@pytest.mark.parametrize("op", ["get", "set"])
def test_a_failing_command_leaves_its_stdout_in_no_frame(
    tmp_path: Path, tail: str, limits: Limits, op: str
) -> None:
    backend = _failing_command(tmp_path, tail, limits)
    with pytest.raises(CredentialError) as err:
        if op == "get":
            backend.get(KEY)
        else:
            backend.set(KEY, Secret("ab"))
    frames = frames_under(err.value, _ROOT)
    assert "_run" in {frame.f_code.co_name for frame in frames}
    for frame in frames:
        leaked = [
            name for name, value in frame.f_locals.items() if holds_secret(value, SECRET, KEY.login)
        ]
        assert not leaked, (frame.f_code.co_name, leaked)
    assert err.value.__cause__ is None
    assert err.value.__context__ is None


@pytest.mark.parametrize(
    ("tail", "limits"),
    [
        ("sys.exit(3)", Limits(credential_command_seconds=10)),
        ("import time; time.sleep(30)", Limits(credential_command_seconds=1)),
        ("pass", Limits(credential_command_output_bytes=4)),
    ],
    ids=["exit_status", "timeout", "limit_exceeded"],
)
@pytest.mark.parametrize("op", ["get", "set"])
def test_a_failing_command_leaves_no_run_frame_alive_without_a_gc_pass(
    tmp_path: Path, op: str, tail: str, limits: Limits
) -> None:
    backend = _failing_command(tmp_path, tail, limits)
    gc.collect()
    gc.disable()
    try:
        before = live_run_frames("command_backend")
        with pytest.raises(CredentialError) as err:
            if op == "get":
                backend.get(KEY)
            else:
                backend.set(KEY, Secret("pw-NEW-canary-1"))
        del err
        left = [f for f in live_run_frames("command_backend") if all(f is not b for b in before)]
        assert left == []
    finally:
        gc.enable()


NEW = "pw-NEW-canary-9c1"  # pii-check: ignore


def _assert_new_secret_in_no_frame(err: BaseException, *names: str) -> None:
    frames = [frame for frame, _ in traceback.walk_tb(err.__traceback__)]
    assert set(names) <= {frame.f_code.co_name for frame in frames}
    for frame in frames:
        leaked = [
            name for name, value in frame.f_locals.items() if holds_secret(value, NEW, KEY.login)
        ]
        assert not leaked, (frame.f_code.co_name, leaked)


def _set_command(tmp_path: Path, tail: str, limits: Limits) -> CommandBackend:
    data = tmp_path / "data"
    data.mkdir()
    argv = py("import sys; sys.stdin.buffer.read(); " + tail)
    return CommandBackend(data, argv, set_argv=argv, limits=limits)


@pytest.mark.parametrize(
    ("tail", "limits"),
    [
        ("sys.exit(3)", Limits(credential_command_seconds=10)),
        ("import time; time.sleep(30)", Limits(credential_command_seconds=1)),
        ("sys.stdout.write('x' * 99)", Limits(credential_command_output_bytes=40)),
    ],
    ids=["exit_status", "timeout", "limit_exceeded"],
)
def test_a_failing_command_set_leaves_the_new_secret_in_no_frame(
    tmp_path: Path, tail: str, limits: Limits
) -> None:
    backend = _set_command(tmp_path, tail, limits)
    with pytest.raises(CredentialError) as err:
        backend.set(KEY, Secret(NEW))
    _assert_new_secret_in_no_frame(err.value, "set", "_run")


def test_a_command_set_cut_short_by_a_base_exception_leaves_the_new_secret_in_no_frame(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = _set_command(tmp_path, "pass", Limits(credential_command_seconds=10))
    monkeypatch.setattr("mailferret.credentials.command_backend.register_secret", _refuse)
    with pytest.raises(_Interrupt) as err:
        backend.set(KEY, Secret(NEW))
    _assert_new_secret_in_no_frame(err.value, "set")


def test_a_failing_keyring_set_leaves_the_new_secret_in_no_frame(tmp_path: Path) -> None:
    backend = KeyringBackend(tmp_path / "data", environ={}, argv=py("import sys; sys.exit(1)"))
    with pytest.raises(CredentialError) as err:
        backend.set(KEY, Secret(NEW))
    _assert_new_secret_in_no_frame(err.value, "set", "_run")


def test_a_keyring_set_cut_short_by_a_base_exception_leaves_the_new_secret_in_no_frame(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def interrupted(
        self: KeyringBackend, op: str, key: EntryKey | None, secret: Any = None
    ) -> bytes:
        raise _Interrupt

    monkeypatch.setattr(KeyringBackend, "_run", interrupted)
    with pytest.raises(_Interrupt) as err:
        KeyringBackend(tmp_path / "data").set(KEY, Secret(NEW))
    _assert_new_secret_in_no_frame(err.value, "set", "interrupted")


def test_a_probe_that_cannot_start_leaves_the_new_secret_in_no_frame(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*args: Any, **kwargs: Any) -> None:
        raise _Interrupt

    monkeypatch.setattr("mailferret.credentials.probe.run_bounded", refuse)
    usable = types.SimpleNamespace(usable=True, status="ok", address=None)
    monkeypatch.setattr("mailferret.credentials.probe.check_bus_address", lambda _: usable)
    monkeypatch.setattr("mailferret.credentials.probe.process_cwd", lambda *a, **k: tmp_path)
    backend = KeyringBackend(tmp_path / "data", environ={})
    with pytest.raises(_Interrupt) as err:
        backend.set(KEY, Secret(NEW))
    _assert_new_secret_in_no_frame(err.value, "set", "_run", "run_probe")


def test_a_set_refused_before_any_work_leaves_the_new_secret_in_no_frame(tmp_path: Path) -> None:
    no_set = CommandBackend(tmp_path / "data", py("pass"))
    read_only = CommandBackend(tmp_path / "data", py("pass"), py("pass")).read_only()
    keyring_read_only = KeyringBackend(tmp_path / "data").read_only()
    for backend in (no_set, read_only, keyring_read_only):
        with pytest.raises(CredentialError) as err:
            backend.set(KEY, Secret(NEW))
        _assert_new_secret_in_no_frame(err.value, "set")


def _chain_members() -> tuple[ValueError, ValueError, ValueError]:
    def leaky(name: str) -> ValueError:
        held = NEW
        try:
            raise ValueError(name, len(held))
        except ValueError as err:
            return err

    return leaky("cause"), leaky("context"), leaky("member")


def _frames_of(err: BaseException) -> list[types.FrameType]:
    return [frame for frame, _ in traceback.walk_tb(err.__traceback__)]


def _assert_chain_cleared(members: tuple[ValueError, ...]) -> None:
    frames = [frame for member in members for frame in _frames_of(member)]
    assert {frame.f_code.co_name for frame in frames} == {"leaky"}
    for frame in frames:
        assert not holds_secret(dict(frame.f_locals), NEW, KEY.login)


def _chained_failure() -> tuple[BaseException, tuple[ValueError, ...]]:
    cause, context, member = _chain_members()
    try:
        raise ExceptionGroup("group", [member]) from cause
    except ExceptionGroup as group:
        group.__context__ = context
        return group, (cause, context, member)
    raise AssertionError


def _failing_set(backend: Any, monkeypatch: pytest.MonkeyPatch, group: BaseException) -> None:
    def raising(*args: Any, **kwargs: Any) -> bytes:
        raise group

    monkeypatch.setattr(type(backend), "_run", raising)


@pytest.mark.parametrize("kind", ["command", "keyring"])
def test_a_set_clears_the_cause_context_and_group_members_of_its_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    group, members = _chained_failure()
    backend: Any
    if kind == "command":
        backend = CommandBackend(tmp_path / "data", py("pass"), py("pass"))
    else:
        backend = KeyringBackend(tmp_path / "data")
    _failing_set(backend, monkeypatch, group)
    with pytest.raises(ExceptionGroup) as err:
        backend.set(KEY, Secret(NEW))
    assert err.value is group
    _assert_chain_cleared(members)


def _leaky_failure() -> ValueError:
    def leaky() -> ValueError:
        held = SECRET
        try:
            raise ValueError(len(held))
        except ValueError as err:
            return err

    return leaky()


@pytest.mark.parametrize("link", ["cause", "context"])
def test_a_registration_failure_clears_the_frames_of_its_cause_and_context(
    monkeypatch: pytest.MonkeyPatch, link: str
) -> None:
    leaked = _leaky_failure()
    frames = _frames_of(leaked)
    assert [frame.f_code.co_name for frame in frames] == ["leaky"]
    assert holds_secret(dict(frames[0].f_locals), SECRET, KEY.login)

    def failing(secret: str, login: str) -> None:
        if link == "cause":
            raise _Interrupt from leaked
        try:
            raise leaked
        except ValueError:
            raise _Interrupt from None

    monkeypatch.setattr("mailferret.credentials.secret.register_secret", failing)
    with pytest.raises(_Interrupt) as err:
        accept_registered(f"{SECRET}\n".encode(), KEY.login)
    chained = err.value.__cause__ if link == "cause" else err.value.__context__
    assert chained is leaked
    assert not holds_secret(dict(frames[0].f_locals), SECRET, KEY.login)
