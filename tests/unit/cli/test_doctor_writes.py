"""`doctor` on writes: enabled operations and the private directories, without creating any."""

from __future__ import annotations

import importlib

import pytest

from mailferret.approval import ApprovalStore
from tests.support.imap_fake import FakeImapServer, TlsMaterial
from tests.unit.cli.conftest import Env
from tests.unit.cli.test_doctor import run, server, write_config
from tests.unit.registration.support import posix_only

__all__ = ["server"]

NAMES = ("approvals", "audit")
doctor_cli = importlib.import_module("mailferret.cli.doctor")


def test_writes_are_off_and_absent_directories_stay_absent(
    env: Env, server: FakeImapServer, tls_material: TlsMaterial
) -> None:
    write_config(env, server, ca=tls_material.cert_file)
    output = run(env).output
    assert "[info] account work: writes are off" in output
    for name in NAMES:
        assert f"[info] {name} directory: not created yet" in output
        assert not (env.data_dir / name).exists()


def test_enabled_operations_are_listed(
    env: Env, server: FakeImapServer, tls_material: TlsMaterial, writes_enableable: None
) -> None:
    write_config(
        env,
        server,
        ca=tls_material.cert_file,
        extra='[accounts.work.write]\nenabled = true\noperations = ["move", "trash"]\n',
    )
    assert "[info] account work: writes enabled: move, trash" in run(env).output


@posix_only
def test_private_directories_are_ok(
    env: Env, server: FakeImapServer, tls_material: TlsMaterial
) -> None:
    write_config(env, server, ca=tls_material.cert_file)
    for name in NAMES:
        ApprovalStore(env.data_dir / name).ensure_directory()
    output = run(env).output
    for name in NAMES:
        assert f"[ok  ] {name} directory: private" in output
        assert list((env.data_dir / name).iterdir()) == []


def test_without_posix_modes_a_directory_is_not_called_private(
    env: Env,
    server: FakeImapServer,
    tls_material: TlsMaterial,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    write_config(env, server, ca=tls_material.cert_file)
    for name in NAMES:
        ApprovalStore(env.data_dir / name).ensure_directory()
    monkeypatch.setattr(doctor_cli, "posix", lambda: False)
    output = run(env).output
    for name in NAMES:
        assert f"[info] {name} directory: present, its access list is not checked" in output
        assert f"{name} directory: private" not in output


@posix_only
@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize(("problem", "reason"), [("mode", "mode"), ("file", "directory")])
def test_a_failed_directory_check_fails(
    env: Env,
    server: FakeImapServer,
    tls_material: TlsMaterial,
    name: str,
    problem: str,
    reason: str,
) -> None:
    write_config(env, server, ca=tls_material.cert_file)
    env.data_dir.mkdir(mode=0o700)
    path = env.data_dir / name
    if problem == "mode":
        path.mkdir()
        path.chmod(0o750)
    else:
        path.write_text("")
    result = run(env)
    assert result.exit_code != 0
    assert f"[FAIL] {name} directory: unusable, {reason}" in result.output
