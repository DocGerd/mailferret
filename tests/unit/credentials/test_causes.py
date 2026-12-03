"""Credential errors name a fixed, safe cause (T-02, T-03)."""

from __future__ import annotations

import os
import signal
import stat
import sys
import traceback
from pathlib import Path

import pytest

from mailferret.credentials import (
    CommandBackend,
    CredentialBackendError,
    CredentialBackendUnavailable,
    CredentialError,
    CredentialLocked,
    CredentialNotFound,
    EntryKey,
    KeyringBackend,
    Secret,
    bindings,
)
from mailferret.credentials.bindings import write_binding
from mailferret.credentials.errors import (
    Cause,
    CredentialSigningFailed,
    CredentialTimeout,
    CredentialWriteTimeout,
)
from mailferret.credentials.probe import ProbeOutcome, parse_reason, run_probe
from mailferret.limits import Limits
from tests.unit.credentials.helpers import py

KEY = EntryKey("work", "user", "imap.example.com")
MARKER = "zq9-marker-7f3a"
posix_only = pytest.mark.skipif(sys.platform == "win32", reason="POSIX files and signals")
linux_only = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the bus pre-check")
LIMITS = Limits(credential_command_seconds=5)


def command(tmp_path: Path, get: list[str], env: dict[str, str] | None = None) -> CommandBackend:
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    write_binding(data, KEY)
    return CommandBackend(data, get, env=env, limits=LIMITS, environ=dict(os.environ))


def attributes(exc: BaseException) -> str:
    return " ".join(
        [str(exc), repr(exc), repr(exc.args), str(getattr(exc, "message", "")), repr(vars(exc))]
    )


def test_no_cause_keeps_the_fixed_texts() -> None:
    assert str(CredentialBackendError()) == "credential backend failed"
    assert str(CredentialBackendUnavailable()) == (
        "credential backend unavailable; run `mailferret doctor`"
    )
    assert CredentialBackendError().cause_text is None
    assert CredentialBackendError().code == "error"
    assert CredentialBackendUnavailable().code == "backend_unavailable"


@pytest.mark.parametrize(
    ("cause", "text"),
    [
        (Cause.COMMAND_NOT_FOUND, "the command was not found"),
        (Cause.COMMAND_NOT_EXECUTABLE, "the command is not executable"),
        (Cause.COMMAND_NOT_STARTED, "the command could not be started"),
        (Cause.COMMAND_NOT_ABSOLUTE, "the command is not an absolute path"),
        (Cause.COMMAND_ENV_REFUSED, "the configured command environment is not allowed"),
        (Cause.DATA_DIR, "the data directory cannot be created"),
        (Cause.READ_ONLY, "the backend is read-only"),
        (Cause.COMMAND_FAILED, "the command failed"),
        (Cause.BUS_UNSET, "DBUS_SESSION_BUS_ADDRESS is unset"),
        (Cause.BUS_NO_UNIX_ENTRY, "DBUS_SESSION_BUS_ADDRESS has no usable `unix:` entry"),
        (
            Cause.BUS_SOCKET_MISSING,
            "the socket named in DBUS_SESSION_BUS_ADDRESS does not exist",
        ),
        (Cause.NO_KEYRING, "no usable keyring backend is available"),
        (
            Cause.KEYRING_UNLISTED,
            "the active keyring backend is not on the supported list; "
            'use the `command` credential source (`credential_backend = "command"`)',
        ),
        (Cause.PROBE_FAILED, "the keyring probe failed"),
    ],
)
def test_every_cause_has_an_exact_message(cause: Cause, text: str) -> None:
    failed = CredentialBackendError(cause)
    assert str(failed) == f"credential backend failed: {text}"
    assert failed.message == str(failed)
    assert failed.args == (str(failed),)
    assert failed.cause_text == text
    unavailable = CredentialBackendUnavailable(cause)
    assert str(unavailable) == f"credential backend unavailable: {text}; run `mailferret doctor`"


@pytest.mark.parametrize(
    ("cause", "status", "text"),
    [
        (Cause.EXIT_STATUS, 3, "the command exited with status 3"),
        (Cause.EXIT_STATUS, -5, "the command exited with status 0"),
        (Cause.EXIT_STATUS, 2**40, "the command exited with status 4294967295"),
        (Cause.SIGNAL, 9, "the command was killed by signal 9"),
        (Cause.SIGNAL, 0, "the command was killed by signal 1"),
        (Cause.SIGNAL, 10**6, "the command was killed by signal 255"),
        (Cause.EXIT_STATUS, None, "the command failed"),
        (Cause.SIGNAL, None, "the command failed"),
    ],
)
def test_the_status_is_a_clamped_integer(cause: Cause, status: int | None, text: str) -> None:
    assert CredentialBackendError(cause, exit_status=status).cause_text == text


@pytest.mark.parametrize(
    "cls",
    [
        CredentialBackendError,
        CredentialBackendUnavailable,
        CredentialNotFound,
        CredentialLocked,
        CredentialTimeout,
    ],
)
def test_a_free_text_cause_is_refused(cls: type[CredentialError]) -> None:
    with pytest.raises(TypeError):
        cls(MARKER)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        CredentialBackendError(Cause.EXIT_STATUS, exit_status=MARKER)  # type: ignore[arg-type]


def test_causes_never_change_the_other_errors() -> None:
    for cls in (CredentialNotFound, CredentialLocked, CredentialTimeout, CredentialSigningFailed):
        assert str(cls(Cause.NO_KEYRING)) == cls.message
        assert cls(Cause.NO_KEYRING).cause_text is None
    assert str(CredentialWriteTimeout()) == CredentialWriteTimeout.message
    assert CredentialSigningFailed().code == "error"


@posix_only
def test_a_failing_command_names_only_its_exit_status(tmp_path: Path) -> None:
    code = (
        "import sys; sys.stdout.write(sys.argv[1]); sys.stderr.write(sys.argv[1]); "
        "sys.stderr.write(sys.stdin.read()); sys.exit(3)"
    )
    backend = command(tmp_path, [*py(code), MARKER], env={"PASSWORD_STORE_DIR": f"/x/{MARKER}"})
    with pytest.raises(CredentialBackendError) as info:
        backend.get(KEY)
    assert str(info.value) == "credential backend failed: the command exited with status 3"
    assert MARKER not in attributes(info.value)
    assert info.value.__cause__ is None
    assert info.value.__suppress_context__


@posix_only
def test_a_failing_set_names_only_its_exit_status(tmp_path: Path) -> None:
    code = "import sys; sys.stderr.write(sys.stdin.read()); sys.exit(4)"
    backend = CommandBackend(
        tmp_path / "data", py("pass"), py(code), limits=LIMITS, environ=dict(os.environ)
    )
    with pytest.raises(CredentialBackendError) as info:
        backend.set(KEY, Secret(MARKER))
    assert str(info.value) == "credential backend failed: the command exited with status 4"
    assert MARKER not in attributes(info.value)


@posix_only
def test_a_killed_command_names_the_signal(tmp_path: Path) -> None:
    code = f"import os, signal; os.kill(os.getpid(), signal.{signal.SIGKILL.name})"
    with pytest.raises(CredentialBackendError) as info:
        command(tmp_path, py(code)).get(KEY)
    assert str(info.value) == "credential backend failed: the command was killed by signal 9"


@posix_only
def test_a_missing_command_is_named_without_its_path(tmp_path: Path) -> None:
    path = f"/nonexistent-{MARKER}/tool"
    with pytest.raises(CredentialBackendError) as info:
        command(tmp_path, [path, MARKER]).get(KEY)
    assert str(info.value) == "credential backend failed: the command was not found"
    assert MARKER not in attributes(info.value)


@posix_only
def test_a_command_that_is_not_executable_is_named(tmp_path: Path) -> None:
    tool = tmp_path / f"tool-{MARKER}"
    tool.write_text("#!/bin/sh\n", encoding="utf-8")
    tool.chmod(stat.S_IRUSR | stat.S_IWUSR)
    with pytest.raises(CredentialBackendError) as info:
        command(tmp_path, [str(tool)]).get(KEY)
    assert str(info.value) == "credential backend failed: the command is not executable"
    assert MARKER not in attributes(info.value)


@posix_only
def test_a_directory_is_not_executable(tmp_path: Path) -> None:
    with pytest.raises(CredentialBackendError) as info:
        command(tmp_path, [str(tmp_path)]).get(KEY)
    assert info.value.cause_text == "the command is not executable"


@posix_only
def test_an_executable_that_cannot_run_could_not_be_started(tmp_path: Path) -> None:
    tool = tmp_path / "tool"
    tool.write_bytes(b"\x00\x01 not a program")
    tool.chmod(stat.S_IRWXU)
    with pytest.raises(CredentialBackendError) as info:
        command(tmp_path, [str(tool)]).get(KEY)
    assert str(info.value) == "credential backend failed: the command could not be started"


def test_a_relative_command_is_refused(tmp_path: Path) -> None:
    with pytest.raises(CredentialBackendError) as info:
        command(tmp_path, ["pass", "show", MARKER]).get(KEY)
    assert str(info.value) == "credential backend failed: the command is not an absolute path"
    assert MARKER not in attributes(info.value)


@pytest.mark.parametrize(
    "env",
    [
        {f"NOT_ALLOWED_{MARKER}": "x"},
        {"PASSWORD_STORE_DIR": f"a\n{MARKER}"},
        {"PASSWORD_STORE_GPG_OPTS": f"--{MARKER}"},
    ],
)
def test_a_refused_environment_is_named_without_its_content(
    tmp_path: Path, env: dict[str, str]
) -> None:
    with pytest.raises(CredentialBackendError) as info:
        command(tmp_path, py("pass"), env=env).get(KEY)
    assert str(info.value) == (
        "credential backend failed: the configured command environment is not allowed"
    )
    assert MARKER not in attributes(info.value)


def test_an_uncreatable_data_dir_is_named(tmp_path: Path) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("", encoding="utf-8")
    backend = CommandBackend(
        blocker / "data", py("pass"), py("pass"), limits=LIMITS, environ=dict(os.environ)
    )
    with pytest.raises(CredentialBackendError) as info:
        backend.set(KEY, Secret(MARKER))
    assert str(info.value) == "credential backend failed: the data directory cannot be created"


@linux_only
@pytest.mark.parametrize(
    ("bus", "cause"),
    [
        (None, "DBUS_SESSION_BUS_ADDRESS is unset"),
        ("unixexec:path=/bin/sh", "DBUS_SESSION_BUS_ADDRESS has no usable `unix:` entry"),
        (
            "unix:path=/nonexistent-causes-bus",
            "the socket named in DBUS_SESSION_BUS_ADDRESS does not exist",
        ),
    ],
)
def test_the_keyring_bus_statuses_name_their_cause(
    tmp_path: Path, bus: str | None, cause: str
) -> None:
    environ = {"PATH": "/bin"} | ({} if bus is None else {"DBUS_SESSION_BUS_ADDRESS": bus})
    with pytest.raises(CredentialBackendUnavailable) as info:
        KeyringBackend(tmp_path, environ=environ).get(KEY)
    assert str(info.value) == f"credential backend unavailable: {cause}; run `mailferret doctor`"


@pytest.mark.parametrize("bus", [None, "ok"])
def test_an_unavailable_keyring_without_a_bus_problem_names_the_backend(bus: str | None) -> None:
    with pytest.raises(CredentialBackendUnavailable) as info:
        ProbeOutcome("unavailable", bus).raise_for_status()
    assert info.value.cause_text == "no usable keyring backend is available"


def test_a_probe_error_is_named() -> None:
    with pytest.raises(CredentialBackendError) as info:
        ProbeOutcome("error").raise_for_status()
    assert str(info.value) == "credential backend failed: the keyring probe failed"


def test_other_probe_statuses_keep_their_errors() -> None:
    with pytest.raises(CredentialLocked):
        ProbeOutcome("locked").raise_for_status()
    with pytest.raises(CredentialTimeout):
        ProbeOutcome("timeout").raise_for_status()
    ProbeOutcome("ok").raise_for_status()


@pytest.mark.parametrize("reason", ["fail", "null", "plaintext", "chainer_empty", "unlisted"])
def test_a_known_describe_reason_is_accepted(reason: str) -> None:
    assert parse_reason(f'{{"reason": "{reason}"}}'.encode()) == reason


@pytest.mark.parametrize(
    "body",
    [
        b'{"reason": "secret-like-marker"}',
        b'{"reason": null}',
        b'{"reason": 3}',
        b"{}",
        b"[]",
        b"not json",
        b"\xff",
    ],
)
def test_anything_else_in_the_reason_is_dropped(body: bytes) -> None:
    assert parse_reason(body) is None


@linux_only
@pytest.mark.parametrize(
    ("reason", "expected"),
    [("null", "null"), ("secret-like-marker", None)],
)
def test_describe_carries_only_a_known_reason(
    tmp_path: Path, reason: str, expected: str | None
) -> None:
    bus = tmp_path / "bus"
    bus.write_text("")
    code = (
        "import json, sys; "
        f"sys.stdout.write(json.dumps({{'backend': 'k', 'secure': False, 'reason': {reason!r}}})); "
        "sys.exit(11)"
    )
    backend = KeyringBackend(
        tmp_path / "data",
        environ={"PATH": "/bin", "DBUS_SESSION_BUS_ADDRESS": f"unix:path={bus}"},
        argv=py(code),
    )
    description = backend.describe()
    assert (description.status, description.reason) == ("unavailable", expected)


def test_a_non_int_status_is_refused_without_echoing_it() -> None:
    for bad in (MARKER, True, 3.0, b"3"):
        with pytest.raises(TypeError) as info:
            CredentialBackendError(Cause.EXIT_STATUS, exit_status=bad)  # type: ignore[arg-type]
        assert MARKER not in attributes(info.value)


def chain(exc: BaseException | None) -> list[BaseException]:
    out: list[BaseException] = []
    while exc is not None:
        out.append(exc)
        exc = exc.__cause__ or exc.__context__
    return out


@posix_only
def test_a_start_failure_keeps_no_context(tmp_path: Path) -> None:
    with pytest.raises(CredentialBackendError) as info:
        command(tmp_path, [f"/nonexistent-{MARKER}/tool"]).get(KEY)
    assert info.value.__context__ is None
    assert info.value.__cause__ is None
    assert len(chain(info.value)) == 1


@posix_only
def test_an_uncreatable_data_dir_keeps_no_context(tmp_path: Path) -> None:
    blocker = tmp_path / f"file-{MARKER}"
    blocker.write_text("", encoding="utf-8")
    backend = CommandBackend(
        blocker / "data", py("pass"), py("pass"), limits=LIMITS, environ=dict(os.environ)
    )
    with pytest.raises(CredentialBackendError) as info:
        backend.set(KEY, Secret("x"))
    assert info.value.__context__ is None
    with pytest.raises(CredentialBackendError) as probe_info:
        run_probe("describe", None, data_dir=blocker / "data", limits=LIMITS, platform="darwin")
    assert probe_info.value.__context__ is None
    assert (
        str(probe_info.value) == "credential backend failed: the data directory cannot be created"
    )


def _assert_hides_the_os_error(err: CredentialBackendError, tmp_path: Path) -> None:
    assert err.__context__ is None
    assert err.__cause__ is None
    assert str(tmp_path) not in "".join(traceback.format_exception(err))
    assert str(tmp_path) not in attributes(err)


def test_a_failed_binding_write_hides_the_os_error_and_so_its_path(tmp_path: Path) -> None:
    blocker = tmp_path / "data-dir-marker"
    blocker.write_text("")
    with pytest.raises(CredentialBackendError) as err:
        bindings.write_binding(blocker / "data", KEY)
    _assert_hides_the_os_error(err.value, tmp_path)


def test_a_failed_binding_removal_hides_the_os_error_and_so_its_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(self: Path, *, missing_ok: bool = False) -> None:
        raise PermissionError(13, "denied", str(self))

    monkeypatch.setattr(Path, "unlink", refuse)
    with pytest.raises(CredentialBackendError) as err:
        bindings.remove_binding(tmp_path / "data", KEY)
    _assert_hides_the_os_error(err.value, tmp_path)
