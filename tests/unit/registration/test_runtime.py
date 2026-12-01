from __future__ import annotations

import getpass
import http.client
import ssl
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from mailferret.registration import RegistrationError, runtime
from mailferret.registration.runtime import (
    ProcessError,
    Services,
    automount_root,
    login_name,
    pypi_has_release,
    run_process,
)
from tests.unit.registration.support import posix_only


def test_the_release_check_verifies_the_certificate(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[http.client.HTTPSConnection] = []

    def request(self: http.client.HTTPSConnection, *_a: Any, **_k: Any) -> None:
        seen.append(self)

    monkeypatch.setattr(http.client.HTTPSConnection, "request", request)
    monkeypatch.setattr(
        http.client.HTTPSConnection,
        "getresponse",
        lambda _self: type("R", (), {"status": 200})(),
    )
    assert pypi_has_release("1.2.3") is True
    (conn,) = seen
    context = conn._context  # type: ignore[attr-defined]
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is True


@posix_only
def test_a_user_without_a_passwd_entry_is_refused_not_guessed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import pwd

    def missing(_uid: int) -> Any:
        raise KeyError("no entry")

    monkeypatch.setattr(pwd, "getpwuid", missing)
    monkeypatch.setattr(getpass, "getuser", lambda: "someone-else")
    with pytest.raises(RegistrationError, match="passwd"):
        login_name()


@posix_only
def test_the_user_comes_from_the_passwd_entry(monkeypatch: pytest.MonkeyPatch) -> None:
    import pwd

    monkeypatch.setattr(pwd, "getpwuid", lambda _uid: type("P", (), {"pw_name": "from-passwd"})())
    monkeypatch.setattr(getpass, "getuser", lambda: "someone-else")
    assert login_name() == "from-passwd"


def _conf(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "wsl.conf"
    path.write_text(text, encoding="utf-8")
    return path


def test_a_custom_automount_root_is_read(tmp_path: Path) -> None:
    conf = _conf(tmp_path, "[automount]\nenabled = true\nroot = /windir/\n")
    assert automount_root(conf) == Path("/windir")


def test_a_quoted_automount_root_is_unquoted(tmp_path: Path) -> None:
    assert automount_root(_conf(tmp_path, '[automount]\nroot = "/c/mounts"\n')) == Path("/c/mounts")
    assert automount_root(_conf(tmp_path, "[automount]\nroot = '/c/mounts'\n")) == Path("/c/mounts")


def test_a_missing_conf_means_the_default(tmp_path: Path) -> None:
    assert automount_root(tmp_path / "absent") == Path("/mnt")


@pytest.mark.parametrize(
    "text",
    [
        "[automount]\nroot = relative/dir\n",
        "[automount]\nroot =\n",
        '[automount]\nroot = ""\n',
        "[automount]\nroot = /a\x00b\n",
        "[automount]\nroot = /a\x1bb\n",
        "[boot]\nroot = /elsewhere\n",
        "garbage without a section\n",
        "[automount\nroot = /x\n",
        "\x00\x01\x02",
    ],
    ids=[
        "relative",
        "empty",
        "empty-quoted",
        "nul",
        "control",
        "other-section",
        "no-section",
        "broken-header",
        "binary",
    ],
)
def test_an_unusable_conf_means_the_default(tmp_path: Path, text: str) -> None:
    assert automount_root(_conf(tmp_path, text)) == Path("/mnt")


def test_a_duplicated_key_does_not_break_parsing(tmp_path: Path) -> None:
    conf = _conf(tmp_path, "[automount]\nroot = /a\nroot = /b\n[automount]\nroot = /c\n")
    assert automount_root(conf) == Path("/c")


def test_a_non_utf8_conf_means_the_default(tmp_path: Path) -> None:
    path = tmp_path / "wsl.conf"
    path.write_bytes(b"[automount]\nroot = /\xff\xfe\n")
    assert automount_root(path) == Path("/mnt")


def test_the_default_mount_is_read_from_the_conf_at_construction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    conf = _conf(tmp_path, "[automount]\nroot = /windir\n")
    monkeypatch.setattr(runtime, "_WSL_CONF", conf)
    assert Services(data_dir=tmp_path).wsl_mount == Path("/windir")


def _py(code: str) -> list[str]:
    return [sys.executable, "-c", code]


@posix_only
def test_a_helper_that_exits_returns_its_output(tmp_path: Path) -> None:
    result = run_process(
        _py("import sys; print('out'); print('err', file=sys.stderr); sys.exit(3)"), tmp_path
    )
    assert (result.returncode, result.stdout.strip(), result.stderr.strip()) == (3, "out", "err")


@posix_only
def test_output_is_decoded_leniently(tmp_path: Path) -> None:
    code = "import sys; sys.stdout.buffer.write(b'a\\xffb')"
    assert run_process(_py(code), tmp_path).stdout == "a�b"


@posix_only
def test_a_helper_past_the_deadline_is_a_process_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runtime, "REGISTER_HELPER_SECONDS", 0.5)
    with pytest.raises(ProcessError, match="could not run"):
        run_process(_py("import time; time.sleep(30)"), tmp_path)


@posix_only
def test_a_helper_past_the_stdout_cap_is_a_process_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runtime, "_STDOUT_CAP", 1024)
    with pytest.raises(ProcessError, match="limit exceeded"):
        run_process(_py("import sys; sys.stdout.write('x' * 2048)"), tmp_path)


@posix_only
def test_stdout_at_the_cap_is_returned(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runtime, "_STDOUT_CAP", 1024)
    assert (
        run_process(_py("import sys; sys.stdout.write('x' * 1024)"), tmp_path).stdout == "x" * 1024
    )


@posix_only
def test_stderr_past_its_cap_is_truncated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runtime, "_STDERR_CAP", 100)
    result = run_process(_py("import sys; sys.stderr.write('e' * 5000)"), tmp_path)
    assert result.stderr == "e" * 100


@posix_only
def test_a_grandchild_holding_the_output_does_not_block_the_return(tmp_path: Path) -> None:
    started = time.monotonic()
    result = run_process(["sh", "-c", "sleep 20 & echo hi"], tmp_path)
    assert result.stdout.strip() == "hi"
    assert time.monotonic() - started < 10


@posix_only
def test_a_helper_that_cannot_start_is_a_process_error(tmp_path: Path) -> None:
    with pytest.raises(ProcessError, match="could not run"):
        run_process([str(tmp_path / "absent")], tmp_path)
