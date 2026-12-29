"""`doctor` (T-10, T-11, T-17, R5): reports, exits non-zero on failure, never prints a secret."""

from __future__ import annotations

import importlib
import json
import shlex
import sys
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, get_args

import pytest
from click.testing import Result

from mailferret.auth import AuthMarkers
from mailferret.cli import main
from mailferret.cli.context import Deps
from mailferret.credentials import (
    BackendDescription,
    CredentialBackend,
    CredentialBackendError,
    CredentialBackendUnavailable,
    CredentialError,
    CredentialLimitExceeded,
    CredentialLocked,
    CredentialTimeout,
    EntryKey,
    Secret,
)
from mailferret.credentials.bindings import write_binding
from mailferret.credentials.errors import Cause
from mailferret.credentials.keyring_backend import KeyringBackend
from mailferret.credentials.memory import MemoryBackend
from mailferret.credentials.probe import ProbeStatus
from mailferret.imap import ConnectError
from mailferret.limits import Limits
from tests.support.imap_fake import FakeImapServer, TlsMaterial
from tests.unit.cli.conftest import LOGIN, PASSWORD, Env
from tests.unit.cli.test_serve import BREAKS
from tests.unit.registration.support import posix_only, services

doctor_module = importlib.import_module("mailferret.cli.doctor")
DoctorEnv = doctor_module.DoctorEnv
KEY = EntryKey("work", LOGIN, "127.0.0.1")
CAPS = ["IMAP4rev1", "AUTH=PLAIN"]
SENT_BEFORE_LOGIN = {"CAPABILITY", "STARTTLS", "LOGOUT", "NOOP"}


@pytest.fixture(autouse=True)
def _memory_backend_is_read_only(monkeypatch: pytest.MonkeyPatch) -> None:
    accounts = importlib.import_module("mailferret.cli.doctor_accounts")
    real = accounts.read_only

    def read_only(backend: CredentialBackend) -> CredentialBackend:
        return backend if isinstance(backend, MemoryBackend) else real(backend)

    monkeypatch.setattr(accounts, "read_only", read_only)


@pytest.fixture
def server(tls_material: TlsMaterial) -> Iterator[FakeImapServer]:
    with FakeImapServer(tls=tls_material, implicit_tls=True, capabilities=CAPS) as srv:
        yield srv


def write_config(env: Env, server: FakeImapServer, extra: str = "", ca: Path | None = None) -> None:
    ca_line = f"ca_file = {json.dumps(str(ca))}\n" if ca else ""
    env.config.write_text(
        "schema_version = 1\n[accounts.work]\n"
        f'host = "127.0.0.1"\nport = {server.port}\ntls = "implicit"\nlogin = "{LOGIN}"\n'
        f"{ca_line}{extra}",
        encoding="utf-8",
    )


def run(
    env: Env,
    *args: str,
    factory: Callable[..., CredentialBackend] | None = None,
    **overrides: Any,
) -> Result:
    root = env.config.parent
    deps = Deps(env.data_dir, factory or (lambda *_: env.backend))
    obj = DoctorEnv(deps, services(root, run=_no_process, **overrides))
    return env.runner.invoke(
        main, ["doctor", *args, "--config", str(env.config)], obj=obj, catch_exceptions=False
    )


def _no_process(*_: object) -> Any:
    raise AssertionError("doctor ran a process")


def verbs(server: FakeImapServer) -> set[str]:
    return {c.verb for c in server.commands}


def snapshot(root: Path) -> dict[str, bytes]:
    return {
        str(p.relative_to(root)): p.read_bytes() if p.is_file() else b""
        for p in sorted(root.rglob("*"))
    }


@pytest.fixture(autouse=True)
def _trust(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    monkeypatch.delenv("SSL_CERT_DIR", raising=False)


def test_a_healthy_account_passes_without_a_login_or_a_secret_in_the_output(
    env: Env, server: FakeImapServer, tls_material: TlsMaterial
) -> None:
    write_config(env, server, ca=tls_material.cert_file)
    env.backend.set(KEY, Secret(PASSWORD))
    services(env.config.parent)
    before = snapshot(env.config.parent)
    result = run(env)
    assert result.exit_code == 0, result.output
    assert "connected to 127.0.0.1" in result.output
    assert "a secret is stored" in result.output
    assert PASSWORD not in result.output
    assert verbs(server) <= SENT_BEFORE_LOGIN
    assert snapshot(env.config.parent) == before


def test_a_missing_secret_fails_with_the_command_to_run(
    env: Env, server: FakeImapServer, tls_material: TlsMaterial
) -> None:
    write_config(env, server, ca=tls_material.cert_file)
    result = run(env)
    assert result.exit_code != 0
    assert "mailferret auth set work" in result.output


@pytest.mark.parametrize("break_hook", BREAKS)
def test_r5_a_removed_or_reshaped_hook_makes_doctor_fail_and_refuse_to_connect(
    break_hook: Callable[[pytest.MonkeyPatch], None],
    env: Env,
    server: FakeImapServer,
    tls_material: TlsMaterial,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    write_config(env, server, ca=tls_material.cert_file)
    env.backend.set(KEY, Secret(PASSWORD))
    break_hook(monkeypatch)
    result = run(env)
    assert result.exit_code != 0
    assert "[FAIL] imaplib hook self-check (R5)" in result.output
    assert "connection test skipped" in result.output
    assert server.connections == 0
    assert not {"LOGIN", "AUTHENTICATE"} & verbs(server)
    assert PASSWORD not in result.output


@pytest.mark.parametrize("break_hook", BREAKS)
def test_r5_connect_itself_refuses_when_the_upfront_report_is_bypassed(
    break_hook: Callable[[pytest.MonkeyPatch], None],
    env: Env,
    server: FakeImapServer,
    tls_material: TlsMaterial,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    write_config(env, server, ca=tls_material.cert_file)
    break_hook(monkeypatch)
    monkeypatch.setattr(doctor_module, "check_hooks", lambda: None)
    result = run(env)
    assert result.exit_code != 0
    assert "hooks are unavailable" in result.output
    assert server.connections == 0


def test_an_untrusted_certificate_fails_with_the_ca_file_hint(
    env: Env, server: FakeImapServer
) -> None:
    write_config(env, server)
    env.backend.set(KEY, Secret(PASSWORD))
    result = run(env)
    assert result.exit_code != 0
    assert "tls_verify_failed" in result.output
    assert "ca_file" in result.output
    assert not {"LOGIN", "AUTHENTICATE"} & verbs(server)


@pytest.mark.parametrize(
    ("table", "reason"),
    [
        ("[smtp]", "this feature cannot be enabled in this version"),
        ("[accounts.work.write]", "enabled = true needs at least one operation"),
    ],
)
def test_a_config_enabling_smtp_or_a_write_with_no_operation_fails_with_no_connection(
    env: Env, server: FakeImapServer, table: str, reason: str
) -> None:
    write_config(env, server, extra=f"{table}\nenabled = true\n")
    result = run(env)
    assert result.exit_code != 0
    assert "invalid config" in result.output
    assert reason in result.output
    assert server.connections == 0


def test_no_accounts_is_a_warning_not_a_failure(env: Env) -> None:
    env.config.write_text("schema_version = 1\n", encoding="utf-8")
    result = run(env)
    assert result.exit_code == 0
    assert "mailferret setup" in result.output


def test_an_explicit_missing_config_fails_and_names_the_path(env: Env) -> None:
    env.config.unlink()
    result = run(env)
    assert result.exit_code == 1
    assert f"no config file at {env.config} (set by flag or MAILFERRET_CONFIG)" in result.output
    assert "mailferret setup" in result.output


def test_a_missing_default_config_is_only_informational(env: Env) -> None:
    obj = DoctorEnv(Deps(env.data_dir, lambda *_: env.backend), services(env.config.parent))
    result = env.runner.invoke(main, ["doctor"], obj=obj, catch_exceptions=False)
    line = next(x for x in result.output.splitlines() if "no config file at" in x)
    assert line.startswith("[info]")
    assert "default location" in line


@posix_only
def test_a_config_or_directory_writable_by_others_is_warned(
    env: Env, server: FakeImapServer, tls_material: TlsMaterial
) -> None:
    write_config(env, server, ca=tls_material.cert_file)
    env.backend.set(KEY, Secret(PASSWORD))
    env.config.chmod(0o666)
    env.config.parent.chmod(0o777)
    try:
        result = run(env)
    finally:
        env.config.parent.chmod(0o700)
    assert "config file: config.toml is writable by group or others" in result.output
    assert "config directory" in result.output


def test_ca_file_and_the_credential_argv_are_reported(env: Env, server: FakeImapServer) -> None:
    tool = env.config.parent / "tool"
    write_config(
        env,
        server,
        extra=(
            'credential_backend = "command"\n'
            f'[accounts.work.credential_command]\nget = [{json.dumps(str(tool))}, "show", "it"]\n'
        ),
        ca=env.config.parent / "ca.pem",
    )
    result = run(env)
    assert f", ca_file {env.config.parent / 'ca.pem'}" in result.output
    assert f"credential command get: {shlex.join([str(tool), 'show', 'it'])}" in result.output
    assert "executable is missing" in result.output
    assert result.exit_code != 0


def test_a_long_credential_argv_and_ca_file_are_reported_whole(
    env: Env, server: FakeImapServer
) -> None:
    pad = "p" * 150
    long_ca = env.config.parent / ("c" * 150 + ".pem")
    tail = "--LD_PRELOAD_TAIL"
    write_config(
        env,
        server,
        extra=(
            'credential_backend = "command"\n[accounts.work.credential_command]\n'
            f'get = ["/usr/bin/gpg", "--decrypt", "{pad}", "{tail}"]\n'
        ),
        ca=long_ca,
    )
    result = run(env)
    out = result.output.replace("\n", "")
    assert f"credential command get: /usr/bin/gpg --decrypt {pad} {tail}" in out
    assert f", ca_file {long_ca}" in out
    assert "(cut" not in out


def test_an_unreadable_ca_file_keeps_its_reason_before_a_long_path(
    env: Env, server: FakeImapServer
) -> None:
    write_config(env, server, ca=env.config.parent / ("c" * 2000 + ".pem"))
    result = run(env)
    assert "ca_file is not readable: " in result.output
    assert "(cut, " in result.output


def test_a_relative_credential_executable_fails(env: Env, server: FakeImapServer) -> None:
    write_config(
        env,
        server,
        extra=(
            'credential_backend = "command"\n'
            '[accounts.work.credential_command]\nget = ["pass", "show", "it"]\n'
        ),
    )
    result = run(env)
    assert result.exit_code != 0
    assert "must be an absolute path" in result.output


def test_gpg_options_outside_the_allowlist_fail_without_echoing_them(
    env: Env, server: FakeImapServer
) -> None:
    write_config(
        env,
        server,
        extra=(
            'credential_backend = "command"\n[accounts.work.credential_command]\n'
            'get = ["/bin/true"]\nenv = { PASSWORD_STORE_GPG_OPTS = "--output=/x-canary" }\n'
        ),
    )
    result = run(env)
    assert result.exit_code != 0
    assert "outside the allowlist" in result.output
    assert "x-canary" not in result.output


@posix_only
def test_a_command_backend_lookup_is_found_without_printing_the_secret(
    env: Env, server: FakeImapServer, tls_material: TlsMaterial
) -> None:
    tool = env.config.parent / "tool"
    tool.write_text(f"#!/bin/sh\necho {PASSWORD}\n", encoding="utf-8")
    tool.chmod(0o700)
    write_config(
        env,
        server,
        extra=(
            'credential_backend = "command"\n'
            f"[accounts.work.credential_command]\nget = [{json.dumps(str(tool))}]\n"
        ),
        ca=tls_material.cert_file,
    )
    env.data_dir.mkdir()
    write_binding(env.data_dir, KEY)
    result = run(env, factory=Deps().backend_factory)
    assert result.exit_code == 0, result.output
    assert "a secret is stored" in result.output
    assert PASSWORD not in result.output


class _Failing(MemoryBackend):
    def __init__(self, error: CredentialError) -> None:
        super().__init__()
        self._error = error

    def get(self, key: EntryKey) -> Secret:
        raise self._error

    def set(self, key: EntryKey, secret: Secret) -> None:
        raise AssertionError

    def delete(self, key: EntryKey) -> None:
        raise AssertionError

    def describe(self) -> BackendDescription:
        return BackendDescription(kind="command", backend="x", secure=False, status="configured")


@pytest.mark.parametrize(
    ("error", "text"),
    [
        (CredentialLocked(), "locked"),
        (CredentialTimeout(), "timed out"),
        (CredentialBackendUnavailable(), "unavailable"),
        (CredentialLimitExceeded(), "more than the secret limit"),
        (CredentialBackendError(), "lookup failed"),
    ],
)
def test_each_lookup_result_is_named(
    env: Env,
    server: FakeImapServer,
    tls_material: TlsMaterial,
    error: CredentialError,
    text: str,
) -> None:
    write_config(env, server, ca=tls_material.cert_file)
    result = run(env, factory=lambda *_: _Failing(error))
    assert result.exit_code != 0
    assert text in result.output


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the bus pre-check is Linux only")
@pytest.mark.parametrize(
    ("bus", "text"),
    [
        (None, "DBUS_SESSION_BUS_ADDRESS is unset"),
        ("unixexec:path=/bin/sh", "no usable `unix:` entry"),
        ("unix:path=/nonexistent-doctor-bus", "does not exist"),
    ],
)
def test_the_keyring_bus_precheck_is_reported_without_a_probe(
    env: Env,
    server: FakeImapServer,
    tls_material: TlsMaterial,
    bus: str | None,
    text: str,
) -> None:
    write_config(env, server, ca=tls_material.cert_file)
    environ = {} if bus is None else {"DBUS_SESSION_BUS_ADDRESS": bus}
    result = run(env, factory=lambda *_: KeyringBackend(env.data_dir, environ=environ))
    assert result.exit_code != 0
    assert text in result.output
    assert "a secret is stored" not in result.output


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the bus pre-check is Linux only")
def test_on_wsl_an_unavailable_keyring_points_at_the_pass_backend(
    env: Env, server: FakeImapServer, tls_material: TlsMaterial
) -> None:
    write_config(env, server, ca=tls_material.cert_file)
    result = run(
        env,
        factory=lambda *_: KeyringBackend(env.data_dir, environ={"WSL_DISTRO_NAME": "d"}),
    )
    assert "`pass` command backend" in result.output


def _line(output: str, needle: str) -> str:
    lines = [line for line in output.splitlines() if needle in line]
    assert len(lines) == 1, output
    return lines[0]


@pytest.mark.parametrize(
    ("error", "text"),
    [
        (
            CredentialBackendError(Cause.EXIT_STATUS, exit_status=3),
            "the lookup failed: the command exited with status 3",
        ),
        (
            CredentialBackendError(Cause.COMMAND_NOT_FOUND),
            "the lookup failed: the command was not found",
        ),
        (
            CredentialBackendUnavailable(Cause.NO_KEYRING),
            "the backend is unavailable: no usable keyring backend is available",
        ),
    ],
)
def test_a_lookup_failure_names_its_cause_on_the_same_line(
    env: Env,
    server: FakeImapServer,
    tls_material: TlsMaterial,
    error: CredentialError,
    text: str,
) -> None:
    write_config(env, server, ca=tls_material.cert_file)
    result = run(env, factory=lambda *_: _Failing(error))
    assert text in _line(result.output, "the lookup failed" if "lookup" in text else "backend is")


def test_an_uninspectable_backend_names_its_cause(
    env: Env, server: FakeImapServer, tls_material: TlsMaterial
) -> None:
    class Broken(_Failing):
        def describe(self) -> BackendDescription:
            raise CredentialBackendError(Cause.COMMAND_NOT_ABSOLUTE)

    write_config(env, server, ca=tls_material.cert_file)
    result = run(env, factory=lambda *_: Broken(CredentialBackendError()))
    assert (
        "the credential backend could not be inspected: the command is not an absolute path"
        in result.output
    )


_EXAMPLE = "`export DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/$(id -u)/bus`"


@pytest.mark.parametrize(
    ("bus", "reason", "text"),
    [
        ("unset", None, "DBUS_SESSION_BUS_ADDRESS is unset; export it, for example " + _EXAMPLE),
        ("refused", None, "has no usable `unix:` entry; set it to one, for example " + _EXAMPLE),
        ("missing_path", None, "socket named in DBUS_SESSION_BUS_ADDRESS does not exist"),
        ("ok", "null", "no usable keyring backend is available; install and start"),
        (None, "plaintext", "no usable keyring backend is available; install and start"),
        (None, "chainer_empty", "no usable keyring backend is available; install and start"),
        (
            None,
            "unlisted",
            'use the `command` credential source (`credential_backend = "command"`)',
        ),
        (None, None, "no usable keyring backend is available; install and start"),
    ],
)
def test_an_unusable_keyring_is_one_plain_failing_line(
    env: Env,
    server: FakeImapServer,
    tls_material: TlsMaterial,
    bus: str | None,
    reason: str | None,
    text: str,
) -> None:
    class Keyring(_Failing):
        def describe(self) -> BackendDescription:
            return BackendDescription("keyring", None, False, "unavailable", bus=bus, reason=reason)

    write_config(env, server, ca=tls_material.cert_file)
    result = run(env, factory=lambda *_: Keyring(CredentialBackendError()))
    assert result.exit_code != 0
    line = _line(result.output, "the system keyring is not usable")
    assert text in line
    assert "not confirmed secure" not in result.output
    assert "not reported" not in result.output


def test_on_wsl_the_pass_pointer_shares_the_failing_line(
    env: Env, server: FakeImapServer, tls_material: TlsMaterial
) -> None:
    class Keyring(_Failing):
        def describe(self) -> BackendDescription:
            return BackendDescription("keyring", None, False, "unavailable", wsl=True, bus="unset")

    write_config(env, server, ca=tls_material.cert_file)
    result = run(env, factory=lambda *_: Keyring(CredentialBackendError()))
    line = _line(result.output, "the system keyring is not usable")
    assert "DBUS_SESSION_BUS_ADDRESS is unset" in line
    assert "`pass` command backend" in line
    assert "rarely available on WSL" in line


def test_the_chosen_backend_is_reported(
    env: Env, server: FakeImapServer, tls_material: TlsMaterial
) -> None:
    class Chosen(_Failing):
        def get(self, key: EntryKey) -> Secret:
            return Secret(PASSWORD)

        def describe(self) -> BackendDescription:
            return BackendDescription("keyring", "SecretService.Keyring", True, "ok", bus="ok")

    write_config(env, server, ca=tls_material.cert_file)
    result = run(env, factory=lambda *_: Chosen(CredentialBackendError()))
    assert result.exit_code == 0, result.output
    assert "credential backend keyring (SecretService.Keyring), secure, ok" in result.output
    assert PASSWORD not in result.output


def test_inconsistent_limits_are_a_failure_not_a_traceback(
    env: Env, server: FakeImapServer
) -> None:
    write_config(env, server, extra="[limits]\nmax_response_line_bytes = 1\n")
    result = run(env)
    assert result.exit_code != 0
    assert "max_response_line_bytes" in result.output
    assert "Traceback" not in result.output
    assert server.connections == 0


def test_a_rejected_login_marker_is_reported_with_the_retry_command(
    env: Env, server: FakeImapServer, tls_material: TlsMaterial
) -> None:
    write_config(env, server, ca=tls_material.cert_file)
    env.backend.set(KEY, Secret(PASSWORD))
    AuthMarkers(env.data_dir).record_rejected(KEY)
    result = run(env)
    assert result.exit_code != 0
    assert "mailferret auth retry work" in result.output


def test_a_free_threaded_interpreter_is_reported_with_the_fix(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    env.config.write_text("schema_version = 1\n", encoding="utf-8")
    monkeypatch.setattr(doctor_module, "free_threaded_build", lambda: True)
    result = run(env)
    assert "install the GIL build of the same minor" in result.output
    assert "'>=3.13,<3.16'" in result.output


def test_an_unenforced_memory_cap_is_reported(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    env.config.write_text("schema_version = 1\n", encoding="utf-8")
    monkeypatch.setattr(doctor_module, "free_threaded_build", lambda: False)
    monkeypatch.setattr(doctor_module, "cap_unenforced_here", lambda: True)
    assert "memory cap is not enforced" in run(env).output


def test_an_unavailable_job_object_is_reported(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    env.config.write_text("schema_version = 1\n", encoding="utf-8")
    monkeypatch.setattr(doctor_module, "free_threaded_build", lambda: False)
    monkeypatch.setattr(doctor_module, "cap_unenforced_here", lambda: False)
    monkeypatch.setattr(doctor_module, "job_memory_cap_unavailable", lambda _bytes: True)
    assert "memory cap cannot be applied" in run(env).output


def test_an_available_job_object_is_not_reported(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    env.config.write_text("schema_version = 1\n", encoding="utf-8")
    monkeypatch.setattr(doctor_module, "job_memory_cap_unavailable", lambda _bytes: False)
    assert "memory cap cannot be applied" not in run(env).output


def _probed_bytes(env: Env, monkeypatch: pytest.MonkeyPatch) -> list[int]:
    probed: list[int] = []
    monkeypatch.setattr(
        doctor_module, "job_memory_cap_unavailable", lambda size: probed.append(size) or False
    )
    run(env)
    return probed


def test_the_job_object_is_probed_with_the_configured_memory_cap(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    env.config.write_text(
        "schema_version = 1\n[limits]\npdf_worker_memory_bytes = 134217728\n", encoding="utf-8"
    )
    assert _probed_bytes(env, monkeypatch) == [134217728]


def test_the_job_object_is_probed_with_the_default_without_a_valid_config(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    default = Limits().pdf_worker_memory_bytes
    env.config.write_text("schema_version = 1\n[limits\n", encoding="utf-8")
    assert _probed_bytes(env, monkeypatch) == [default]
    env.config.write_text(
        "schema_version = 1\n[limits]\npdf_worker_memory_bytes = 1000000000000000\n",
        encoding="utf-8",
    )
    assert _probed_bytes(env, monkeypatch) == [default]


def test_the_interpreter_findings_stay_ahead_of_the_config_failures(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    env.config.write_text("schema_version = 1\n[limits\n", encoding="utf-8")
    monkeypatch.setattr(doctor_module, "job_memory_cap_unavailable", lambda _bytes: True)
    lines = run(env).output.splitlines()
    cap = next(i for i, line in enumerate(lines) if "memory cap cannot be applied" in line)
    hooks = next(i for i, line in enumerate(lines) if "imaplib hook self-check" in line)
    assert cap < hooks
    assert any(line.startswith("[FAIL]") for line in lines[hooks:])


@posix_only
def test_the_output_has_no_control_characters(env: Env) -> None:
    env.config.write_text("schema_version = 1\n", encoding="utf-8")
    nasty = env.config.parent / "bad\x1b[31mname"
    nasty.write_text(json.dumps({}), encoding="utf-8")
    result = run(env, "--desktop-config", str(nasty))
    assert "\x1b" not in result.output
    assert all(c.isprintable() or c == "\n" for c in result.output)


def test_a_connect_that_never_returns_is_cut_off_at_the_deadline(
    env: Env,
    server: FakeImapServer,
    tls_material: TlsMaterial,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    accounts_module = importlib.import_module("mailferret.cli.doctor_accounts")
    release = threading.Event()
    seen: list[object] = []

    def stuck(*_: object, handle: object = None, **__: object) -> None:
        seen.append(handle)
        release.wait(10)
        raise ConnectError("connect_failed")

    monkeypatch.setattr(accounts_module, "connect", stuck)
    write_config(
        env, server, extra="[limits]\ntool_deadline_seconds = 1\n", ca=tls_material.cert_file
    )
    env.backend.set(KEY, Secret(PASSWORD))
    try:
        result = run(env)
    finally:
        release.set()
    assert result.exit_code != 0
    assert "cannot connect (timeout)" in result.output
    assert seen and seen[0] is not None


@posix_only
def test_t11_a_config_symlinked_into_a_group_writable_directory_is_warned(
    env: Env, tmp_path: Path
) -> None:
    shared = tmp_path / "shared"
    shared.mkdir()
    (shared / "config.toml").write_text("schema_version = 1\n", encoding="utf-8")
    (shared / "config.toml").chmod(0o600)
    env.config.unlink()
    env.config.symlink_to(shared / "config.toml")
    shared.chmod(0o777)
    try:
        result = run(env)
    finally:
        shared.chmod(0o700)
    assert "config target directory: shared is writable by group or others" in result.output


@posix_only
def test_t11_a_symlink_chain_with_its_middle_link_in_a_writable_directory_is_warned(
    env: Env, tmp_path: Path
) -> None:
    final = tmp_path / "safe" / "config.toml"
    final.parent.mkdir()
    final.write_text("schema_version = 1\n", encoding="utf-8")
    final.chmod(0o600)
    middle = tmp_path / "shared" / "middle.toml"
    middle.parent.mkdir()
    middle.symlink_to(final)
    env.config.unlink()
    env.config.symlink_to(middle)
    middle.parent.chmod(0o777)
    try:
        result = run(env)
    finally:
        middle.parent.chmod(0o700)
    assert "config symlink directory: shared is writable by group or others" in result.output
    assert "config target directory" not in result.output


@posix_only
def test_a_cyclic_config_symlink_chain_is_a_warning_not_a_hang(env: Env, tmp_path: Path) -> None:
    other = tmp_path / "other.toml"
    env.config.unlink()
    env.config.symlink_to(other)
    other.symlink_to(env.config)
    result = run(env)
    assert "no config file" in result.output


@posix_only
def test_t11_a_plain_symlinked_config_is_warned(env: Env, tmp_path: Path) -> None:
    final = tmp_path / "safe" / "config.toml"
    final.parent.mkdir()
    final.write_text("schema_version = 1\n", encoding="utf-8")
    env.config.unlink()
    env.config.symlink_to(final)
    result = run(env)
    assert "[WARN] the config path goes through a symlink" in result.output
    assert str(final) in result.output


@posix_only
def test_t11_a_symlinked_directory_component_into_a_writable_directory_is_warned(
    env: Env, tmp_path: Path
) -> None:
    safe = tmp_path / "safe"
    safe.mkdir()
    (safe / "config.toml").write_text("schema_version = 1\n", encoding="utf-8")
    shared = tmp_path / "shared"
    shared.mkdir()
    (shared / "alias").symlink_to(safe)
    env.config.unlink()
    env.config.symlink_to(shared / "alias" / "config.toml")
    shared.chmod(0o777)
    try:
        result = run(env)
    finally:
        shared.chmod(0o700)
    assert "config symlink directory: shared is writable by group or others" in result.output


@posix_only
def test_t11_dot_dot_after_a_symlinked_directory_is_resolved_as_the_kernel_does(
    env: Env, tmp_path: Path
) -> None:
    deep = tmp_path / "deep"
    (deep / "x").mkdir(parents=True)
    (deep / "shared").mkdir()
    safe = tmp_path / "safe"
    safe.mkdir()
    (safe / "real.toml").write_text("schema_version = 1\n", encoding="utf-8")
    (deep / "shared" / "link2").symlink_to(safe / "real.toml")
    (deep / "x" / "link1").symlink_to("../shared/link2")
    alias = tmp_path / "alias"
    alias.symlink_to(deep / "x")
    env.config.unlink()
    env.config.symlink_to(alias / "link1")
    (deep / "shared").chmod(0o777)
    try:
        result = run(env)
    finally:
        (deep / "shared").chmod(0o700)
    assert "config symlink directory: shared is writable by group or others" in result.output
    assert str(safe / "real.toml") in result.output


@posix_only
def test_a_symlink_chain_over_the_hop_cap_is_a_warning(env: Env, tmp_path: Path) -> None:
    final = tmp_path / "real.toml"
    final.write_text("schema_version = 1\n", encoding="utf-8")
    previous = final
    for index in range(20):
        link = tmp_path / f"link{index}"
        link.symlink_to(previous)
        previous = link
    env.config.unlink()
    env.config.symlink_to(previous)
    result = run(env)
    assert "cyclic or too many to follow" in result.output


@posix_only
def test_doctor_leaves_an_absent_data_dir_absent(
    env: Env,
    server: FakeImapServer,
    tls_material: TlsMaterial,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bus = tmp_path / "bus"
    bus.write_text("")
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", f"unix:path={bus}")
    write_config(env, server, ca=tls_material.cert_file)
    assert not env.data_dir.exists()
    run(env, factory=Deps().backend_factory)
    assert not env.data_dir.exists()


_KEYRING_FAILURES = {"error": "keyring probe failed", "timeout": "keyring probe timed out"}
_UNHEALTHY = [status for status in get_args(ProbeStatus) if status not in ("ok", "locked")]


@pytest.mark.parametrize("status", _UNHEALTHY)
@pytest.mark.parametrize("kind", ["keyring", "command"])
def test_an_unhealthy_probe_is_not_looked_up(
    env: Env, server: FakeImapServer, tls_material: TlsMaterial, kind: str, status: str
) -> None:
    looked_up: list[EntryKey] = []
    described: list[str] = []

    class Failed(_Failing):
        def get(self, key: EntryKey) -> Secret:
            looked_up.append(key)
            raise CredentialBackendError()

        def describe(self) -> BackendDescription:
            described.append(status)
            return BackendDescription(kind, None, False, status)

    write_config(env, server, ca=tls_material.cert_file)
    result = run(env, factory=lambda *_: Failed(CredentialBackendError()))
    assert described
    assert looked_up == []
    assert (_KEYRING_FAILURES.get(status, "keyring") if kind == "keyring" else status) in (
        result.output
    )
    assert "a secret is stored" not in result.output
    assert "unlock" not in result.output


@pytest.mark.parametrize("kind", ["keyring", "command"])
def test_a_locked_backend_is_not_looked_up(
    env: Env, server: FakeImapServer, tls_material: TlsMaterial, kind: str
) -> None:
    looked_up: list[EntryKey] = []

    class Locked(_Failing):
        def get(self, key: EntryKey) -> Secret:
            looked_up.append(key)
            raise CredentialLocked()

        def describe(self) -> BackendDescription:
            return BackendDescription(kind, None, False, "locked")

    write_config(env, server, ca=tls_material.cert_file)
    result = run(env, factory=lambda *_: Locked(CredentialLocked()))
    assert looked_up == []
    assert "locked" in result.output
    assert "a secret is stored" not in result.output
    assert "the credential store is locked" not in result.output
