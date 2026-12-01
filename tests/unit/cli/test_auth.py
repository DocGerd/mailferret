"""`auth set` and `auth retry` (T-01, T-02, T-03, T-11, T-16, T-20)."""

from __future__ import annotations

import contextlib
import inspect
import io
import json
import os
import sys
import threading
import time
import types
from collections.abc import Callable, Iterator
from pathlib import Path

import click
import pytest
from click.testing import CliRunner

from mailferret.auth import AuthMarkers
from mailferret.auth.markers import attempt_path
from mailferret.cli import main
from mailferret.cli.auth import check_channel
from mailferret.credentials import CredentialBackendError, EntryKey
from mailferret.credentials.bindings import check_binding
from mailferret.limits import AUTH_STDIN_SECONDS
from tests.unit.cli.conftest import CONFIG, HOST, LOGIN, PASSWORD, Env, auth_cli

KEY = EntryKey("work", LOGIN, HOST)
Tty = Callable[[bool], None]


def _stored(env: Env) -> str:
    return env.backend.get(KEY).reveal()


def test_a_piped_stdin_without_the_flag_is_refused_before_getpass(env: Env, tty: Tty) -> None:
    tty(False)
    result = env.run("auth", "set", "work", input=PASSWORD)
    assert result.exit_code != 0
    assert env.prompts == []
    assert PASSWORD not in result.output


def test_a_tty_prompts_twice_and_stores(env: Env, tty: Tty) -> None:
    tty(True)
    result = env.run("auth", "set", "work")
    assert result.exit_code == 0, result.output
    assert env.prompts == ["Password: ", "Repeat: "]
    assert _stored(env) == PASSWORD
    assert PASSWORD not in result.output


def test_two_different_entries_store_nothing(
    env: Env, tty: Tty, monkeypatch: pytest.MonkeyPatch
) -> None:
    tty(True)
    answers = iter(["one", "two"])
    monkeypatch.setattr("getpass.getpass", lambda prompt="": next(answers))
    assert env.run("auth", "set", "work").exit_code != 0
    assert env.backend._store == {}


@pytest.mark.parametrize(
    ("variables", "refused"),
    [
        ({}, False),
        ({"CLAUDECODE": "1"}, True),
        ({"CLAUDE_CODE_CHILD_SESSION": "1"}, True),
        ({"CLAUDE_CODE_CHILD_SESSION": ""}, True),
        ({"CLAUDECODE": "1", "CLAUDE_CODE_CHILD_SESSION": "1"}, True),
        ({"CLAUDECODE": "0"}, False),
    ],
)
def test_stdin_is_refused_under_the_agent_variables(
    env: Env,
    tty: Tty,
    monkeypatch: pytest.MonkeyPatch,
    variables: dict[str, str],
    refused: bool,
) -> None:
    tty(False)
    for name, value in variables.items():
        monkeypatch.setenv(name, value)
    result = env.run("auth", "set", "work", "--stdin", input=PASSWORD + "\n")
    assert (result.exit_code != 0) is refused
    assert env.backend._store == ({} if refused else {(KEY.service, KEY.username): PASSWORD})
    assert PASSWORD not in result.output


def test_the_tty_prompt_still_works_under_the_agent_variables(
    env: Env, tty: Tty, monkeypatch: pytest.MonkeyPatch
) -> None:
    tty(True)
    monkeypatch.setenv("CLAUDECODE", "1")
    assert env.run("auth", "set", "work").exit_code == 0


@pytest.mark.parametrize(
    ("raw", "expected"),
    [(b"pw\n", "pw"), (b"pw\r\n", "pw"), (b"pw", "pw"), (b" pw \n", " pw ")],
)
def test_one_trailing_line_ending_is_stripped(
    env: Env, tty: Tty, raw: bytes, expected: str
) -> None:
    tty(False)
    assert env.run("auth", "set", "work", "--stdin", input=raw).exit_code == 0
    assert _stored(env) == expected


@pytest.mark.parametrize(
    "raw", [b"", b"\n", b"a\nb\n", b"pw\n\n", b"a\x00b", b"\xff\xfe", b"x" * 5000, b"pw\r\r\n"]
)
def test_a_secret_a_get_would_refuse_is_refused_before_any_backend_call(
    env: Env, tty: Tty, raw: bytes
) -> None:
    tty(False)
    assert env.run("auth", "set", "work", "--stdin", input=raw).exit_code != 0
    assert env.backend._store == {}


def test_a_success_clears_the_login_markers(env: Env, tty: Tty) -> None:
    tty(True)
    markers = AuthMarkers(env.data_dir)
    markers.record_rejected(KEY)
    assert markers.blocked(KEY) == "rejected"
    assert env.run("auth", "set", "work").exit_code == 0
    assert markers.blocked(KEY) is None


def test_a_value_that_does_not_read_back_keeps_the_markers(env: Env, tty: Tty) -> None:
    tty(True)
    markers = AuthMarkers(env.data_dir)
    markers.record_rejected(KEY)
    env.backend.set = lambda key, secret: None  # type: ignore[method-assign]
    assert env.run("auth", "set", "work").exit_code != 0
    assert markers.blocked(KEY) == "rejected"


def test_retry_clears_the_markers_after_a_tty_confirmation(env: Env, tty: Tty) -> None:
    tty(True)
    markers = AuthMarkers(env.data_dir)
    markers.record_rejected(KEY)
    assert env.run("auth", "retry", "work", input="y\n").exit_code == 0
    assert markers.blocked(KEY) is None
    assert env.prompts == []


def test_retry_declined_keeps_the_markers(env: Env, tty: Tty) -> None:
    tty(True)
    markers = AuthMarkers(env.data_dir)
    markers.record_rejected(KEY)
    assert env.run("auth", "retry", "work", input="n\n").exit_code != 0
    assert markers.blocked(KEY) == "rejected"


@pytest.mark.parametrize(
    "variables",
    [
        {"CLAUDECODE": "1"},
        {"CLAUDE_CODE_CHILD_SESSION": "1"},
        {"CLAUDE_CODE_CHILD_SESSION": ""},
        {"CLAUDE_CODE_CHILD_SESSION": "0"},
    ],
)
def test_retry_is_refused_under_the_agent_variables(
    env: Env, tty: Tty, monkeypatch: pytest.MonkeyPatch, variables: dict[str, str]
) -> None:
    tty(True)
    for name, value in variables.items():
        monkeypatch.setenv(name, value)
    markers = AuthMarkers(env.data_dir)
    markers.record_rejected(KEY)
    assert env.run("auth", "retry", "work", input="y\n").exit_code != 0
    assert markers.blocked(KEY) == "rejected"


@pytest.mark.parametrize("answer", ["\n", ""])
def test_retry_with_an_empty_confirmation_keeps_the_markers(
    env: Env, tty: Tty, answer: str
) -> None:
    tty(True)
    markers = AuthMarkers(env.data_dir)
    markers.record_rejected(KEY)
    assert env.run("auth", "retry", "work", input=answer).exit_code != 0
    assert markers.blocked(KEY) == "rejected"


def test_retry_is_refused_without_a_tty(env: Env, tty: Tty) -> None:
    tty(False)
    markers = AuthMarkers(env.data_dir)
    markers.record_rejected(KEY)
    assert env.run("auth", "retry", "work", input="y\n").exit_code != 0
    assert markers.blocked(KEY) == "rejected"


def test_retry_does_not_report_success_while_a_marker_stays(
    env: Env, tty: Tty, monkeypatch: pytest.MonkeyPatch
) -> None:
    tty(True)
    monkeypatch.setattr(AuthMarkers, "clear", lambda self, key: None)
    AuthMarkers(env.data_dir).record_rejected(KEY)
    result = env.run("auth", "retry", "work", input="y\n")
    assert result.exit_code != 0
    assert "Cleared" not in result.output


def test_an_unknown_account_is_refused_without_prompting(env: Env, tty: Tty) -> None:
    tty(True)
    for args in (("auth", "set", "nope"), ("auth", "retry", "nope")):
        result = env.run(*args)
        assert result.exit_code != 0
        assert "work" in result.output
    assert env.prompts == []


def _command_config(get: str, set_: str | None) -> str:
    exe = json.dumps(sys.executable)
    lines = [
        CONFIG.rstrip(),
        'credential_backend = "command"',
        "[accounts.work.credential_command]",
    ]
    lines.append(f'get = [{exe}, "-c", {json.dumps(get)}]')
    if set_ is not None:
        lines.append(f'set = [{exe}, "-c", {json.dumps(set_)}]')
    return "\n".join(lines) + "\n"


def test_a_get_only_command_account_is_bound_in_a_fresh_data_dir(env: Env, tty: Tty) -> None:
    tty(True)
    env.config.write_text(_command_config("print('stored-elsewhere')", None), encoding="utf-8")
    assert not env.data_dir.exists()
    result = env.run("auth", "set", "work", input="y\n", memory=False)
    assert result.exit_code == 0, result.output
    assert "Bound" in result.output
    assert check_binding(env.data_dir, KEY)
    assert env.prompts == []


def test_a_get_only_bind_clears_the_markers(env: Env, tty: Tty) -> None:
    tty(True)
    env.config.write_text(_command_config("print('stored-elsewhere')", None), encoding="utf-8")
    markers = AuthMarkers(env.data_dir)
    markers.record_rejected(KEY)
    assert env.run("auth", "set", "work", input="y\n", memory=False).exit_code == 0
    assert markers.blocked(KEY) is None


def test_a_get_only_bind_applies_the_retry_gate(
    env: Env, tty: Tty, monkeypatch: pytest.MonkeyPatch
) -> None:
    env.config.write_text(_command_config("print('stored-elsewhere')", None), encoding="utf-8")
    markers = AuthMarkers(env.data_dir)
    markers.record_rejected(KEY)
    tty(False)
    result = env.run("auth", "set", "work", "--stdin", input="x\n", memory=False)
    assert result.exit_code != 0
    tty(True)
    assert env.run("auth", "set", "work", input="n\n", memory=False).exit_code != 0
    assert env.run("auth", "set", "work", input="\n", memory=False).exit_code != 0
    monkeypatch.setenv("CLAUDECODE", "1")
    assert env.run("auth", "set", "work", input="y\n", memory=False).exit_code != 0
    assert markers.blocked(KEY) == "rejected"
    assert not check_binding(env.data_dir, KEY)


def test_stdin_with_a_get_only_command_account_is_refused_and_says_why(env: Env, tty: Tty) -> None:
    env.config.write_text(_command_config("print('stored-elsewhere')", None), encoding="utf-8")
    markers = AuthMarkers(env.data_dir)
    markers.record_rejected(KEY)
    tty(False)
    result = env.run("auth", "set", "work", "--stdin", input="y\n", memory=False)
    assert result.exit_code != 0
    assert "--stdin does not apply" in result.output
    assert "mailferret auth set work" in result.output
    assert markers.blocked(KEY) == "rejected"
    assert not check_binding(env.data_dir, KEY)


def test_a_get_only_bind_is_refused_off_a_tty_without_the_flag(env: Env, tty: Tty) -> None:
    env.config.write_text(_command_config("print('stored-elsewhere')", None), encoding="utf-8")
    tty(False)
    result = env.run("auth", "set", "work", input="y\n", memory=False)
    assert result.exit_code != 0
    assert "not a terminal" in result.output
    assert not check_binding(env.data_dir, KEY)


def test_a_get_only_bind_names_the_login_and_host_in_its_confirmation(env: Env, tty: Tty) -> None:
    tty(True)
    env.config.write_text(_command_config("print('stored-elsewhere')", None), encoding="utf-8")
    result = env.run("auth", "set", "work", input="y\n", memory=False)
    assert result.exit_code == 0, result.output
    assert f"{LOGIN}@{HOST}" in result.output


@pytest.mark.parametrize("value", ["1", "0", ""])
def test_a_get_only_bind_is_refused_under_any_child_session_value(
    env: Env, tty: Tty, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    tty(True)
    monkeypatch.setenv("CLAUDE_CODE_CHILD_SESSION", value)
    env.config.write_text(_command_config("print('stored-elsewhere')", None), encoding="utf-8")
    markers = AuthMarkers(env.data_dir)
    markers.record_rejected(KEY)
    result = env.run("auth", "set", "work", input="y\n", memory=False)
    assert result.exit_code != 0
    assert "refused inside Claude Code" in result.output
    assert markers.blocked(KEY) == "rejected"
    assert not check_binding(env.data_dir, KEY)


def test_a_get_only_command_account_whose_secret_is_refused_stays_unbound(
    env: Env, tty: Tty
) -> None:
    tty(True)
    env.config.write_text(_command_config("", None), encoding="utf-8")
    env.data_dir.mkdir()
    result = env.run("auth", "set", "work", input="y\n", memory=False)
    assert result.exit_code != 0
    assert "secret rule" in result.output
    assert not check_binding(env.data_dir, KEY)


def test_a_failed_read_back_of_a_command_account_leaves_no_binding(env: Env, tty: Tty) -> None:
    tty(False)
    env.config.write_text(_command_config("print('other')", "pass"), encoding="utf-8")
    result = env.run("auth", "set", "work", "--stdin", input=PASSWORD, memory=False)
    assert result.exit_code != 0
    assert not check_binding(env.data_dir, KEY)


def test_a_get_failure_after_a_set_leaves_no_binding(env: Env, tty: Tty) -> None:
    tty(False)
    env.config.write_text(
        _command_config("import sys; sys.exit(1)", "import sys; sys.stdin.read()"),
        encoding="utf-8",
    )
    result = env.run("auth", "set", "work", "--stdin", input=PASSWORD, memory=False)
    assert result.exit_code != 0
    assert not check_binding(env.data_dir, KEY)


def test_a_command_account_writes_its_binding_and_round_trips(
    env: Env, tty: Tty, tmp_path: Path
) -> None:
    tty(False)
    store = tmp_path / "store.txt"
    env.config.write_text(
        _command_config(
            f"import sys; sys.stdout.write(open({str(store)!r}).read())",
            f"import sys; open({str(store)!r}, 'w').write(sys.stdin.read())",
        ),
        encoding="utf-8",
    )
    result = env.run("auth", "set", "work", "--stdin", input=PASSWORD + "\n", memory=False)
    assert result.exit_code == 0, result.output
    assert store.read_text() == PASSWORD + "\n"
    assert check_binding(env.data_dir, KEY)
    assert PASSWORD not in result.output


def test_a_command_that_never_reads_stdin_is_not_counted_as_stored(env: Env, tty: Tty) -> None:
    tty(False)
    env.config.write_text(_command_config("print('other')", "pass"), encoding="utf-8")
    result = env.run("auth", "set", "work", "--stdin", input=PASSWORD, memory=False)
    assert result.exit_code != 0
    assert PASSWORD not in result.output
    assert not check_binding(env.data_dir, KEY)


@pytest.mark.parametrize("answer", ["", "a\x00b", "x" * 4096])
def test_the_tty_path_refuses_what_a_get_would_refuse(
    env: Env, tty: Tty, monkeypatch: pytest.MonkeyPatch, answer: str
) -> None:
    tty(True)
    monkeypatch.setattr("getpass.getpass", lambda prompt="": answer)
    assert env.run("auth", "set", "work").exit_code != 0
    assert env.backend._store == {}


class _Recording(io.BytesIO):
    def __init__(self, data: bytes) -> None:
        super().__init__(data)
        self.asked: list[int] = []

    def read(self, size: int | None = -1) -> bytes:
        self.asked.append(-1 if size is None else size)
        return super().read(size)


def test_stdin_is_read_with_a_bound(env: Env, tty: Tty) -> None:
    tty(False)
    stream = _Recording(b"x" * 100_000)
    result = env.run("auth", "set", "work", "--stdin", input=stream)
    assert result.exit_code != 0
    assert stream.asked and all(0 <= n <= 4097 for n in stream.asked)
    assert stream.tell() <= 4097


def test_stdin_at_the_l22_boundary(env: Env, tty: Tty) -> None:
    tty(False)
    assert env.run("auth", "set", "work", "--stdin", input=b"x" * 4096).exit_code != 0
    assert env.backend._store == {}
    assert env.run("auth", "set", "work", "--stdin", input=b"x" * 4095 + b"\n").exit_code == 0


def test_stdin_is_refused_on_a_terminal_so_the_password_is_never_echoed(env: Env, tty: Tty) -> None:
    tty(True)
    result = env.run("auth", "set", "work", "--stdin", input=PASSWORD + "\n")
    assert result.exit_code != 0
    assert "hidden prompt" in result.output
    assert env.prompts == []
    assert env.backend._store == {}
    assert PASSWORD not in result.output


@pytest.fixture
def pipe() -> Iterator[tuple[io.BufferedReader, int]]:
    read_fd, write_fd = os.pipe()
    reader = os.fdopen(read_fd, "rb")
    yield reader, write_fd
    with contextlib.suppress(OSError):
        os.close(write_fd)
    reader.close()


def test_stdin_from_a_real_pipe_is_read_and_stored(
    env: Env, tty: Tty, pipe: tuple[io.BufferedReader, int], monkeypatch: pytest.MonkeyPatch
) -> None:
    tty(False)
    reader, write_fd = pipe
    os.write(write_fd, PASSWORD.encode() + b"\n")
    os.close(write_fd)
    reads: list[int] = []
    real = auth_cli._read_fd

    def spy(fd: int, limit: int, timeout: float) -> bytes:
        reads.append(fd)
        return real(fd, limit, timeout)

    monkeypatch.setattr(auth_cli, "_read_fd", spy)
    result = env.run("auth", "set", "work", "--stdin", input=reader)
    assert reads
    assert result.exit_code == 0, result.output
    assert _stored(env) == PASSWORD


def test_stdin_over_the_limit_on_a_real_pipe_is_refused(
    env: Env, tty: Tty, pipe: tuple[io.BufferedReader, int]
) -> None:
    tty(False)
    reader, write_fd = pipe
    writer = threading.Thread(target=os.write, args=(write_fd, b"x" * 5000), daemon=True)
    writer.start()
    result = env.run("auth", "set", "work", "--stdin", input=reader)
    writer.join(10)
    assert not writer.is_alive()
    assert result.exit_code != 0
    assert env.backend._store == {}


def test_a_stdin_that_never_ends_times_out_instead_of_hanging(
    monkeypatch: pytest.MonkeyPatch, pipe: tuple[io.BufferedReader, int]
) -> None:
    reader, write_fd = pipe
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(reader))
    os.write(write_fd, b"pw")
    started = time.monotonic()
    with pytest.raises(click.ClickException, match="timed out"):
        auth_cli.read_stdin(4096, timeout=0.2)
    assert time.monotonic() - started < 5


def test_a_stdin_that_cannot_be_read_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    fd = os.open(os.devnull, os.O_RDONLY)
    os.close(fd)

    class Closed:
        buffer = types.SimpleNamespace(fileno=lambda: fd)

    monkeypatch.setattr(sys, "stdin", Closed())
    with pytest.raises(click.ClickException, match="cannot read stdin"):
        auth_cli.read_stdin(4096, timeout=5)


def test_the_account_login_and_host_are_shown_before_the_password_is_asked(
    env: Env, tty: Tty, monkeypatch: pytest.MonkeyPatch
) -> None:
    tty(True)
    events: list[str] = []
    echo = click.echo

    def recording_echo(message: str, **kwargs: bool) -> None:
        events.append(f"echo:{message}")
        echo(message, **kwargs)

    def recording_getpass(prompt: str = "") -> str:
        events.append(f"prompt:{prompt}")
        return PASSWORD

    monkeypatch.setattr(click, "echo", recording_echo)
    monkeypatch.setattr("getpass.getpass", recording_getpass)
    result = env.run("auth", "set", "work")
    assert result.exit_code == 0, result.output
    assert events[0].startswith("echo:") and f"{LOGIN}@{HOST}" in events[0]
    assert events[1:3] == ["prompt:Password: ", "prompt:Repeat: "]


def _odd_attempt(env: Env) -> Path:
    stem = attempt_path(env.data_dir, KEY, 1).name.removesuffix(".1.json")
    env.data_dir.mkdir(parents=True, exist_ok=True)
    path = env.data_dir / f"{stem}.x.json"
    path.write_text("{}", encoding="utf-8")
    return path


@pytest.mark.parametrize("verb", ["set", "retry"])
def test_an_unclearable_marker_is_never_reported_as_cleared(env: Env, tty: Tty, verb: str) -> None:
    tty(True)
    odd = _odd_attempt(env)
    result = env.run("auth", verb, "work", input="y\n")
    assert result.exit_code != 0
    assert "could not clear" in result.output
    assert "Stored" not in result.output
    assert "Cleared" not in result.output
    assert odd.exists()


@pytest.mark.parametrize("verb", ["set", "retry"])
def test_an_attempt_in_flight_is_kept_and_named(env: Env, tty: Tty, verb: str) -> None:
    tty(True)
    markers = AuthMarkers(env.data_dir)
    attempt = markers.begin_attempt(KEY)
    result = env.run("auth", verb, "work", input="y\n")
    assert result.exit_code != 0
    assert "in progress or paused" in result.output
    assert "mailferret auth retry work" in result.output
    assert "Stored" not in result.output
    assert "Cleared" not in result.output
    assert attempt_path(env.data_dir, KEY, attempt.generation).exists()
    assert markers.blocked(KEY) == "indeterminate"


def _failing_remove(*_: object) -> None:
    raise CredentialBackendError


def test_a_failing_set_command_names_its_cause_and_nothing_else(env: Env, tty: Tty) -> None:
    tty(False)
    marker = "zq9-marker-7f3a"
    code = f"import sys; sys.stdin.read(); sys.stderr.write({marker!r}); sys.exit(3)"
    env.config.write_text(_command_config("pass", code), encoding="utf-8")
    result = env.run("auth", "set", "work", "--stdin", input=PASSWORD, memory=False)
    assert result.exit_code != 0
    assert "credential backend failed: the command exited with status 3" in result.output
    assert marker not in result.output
    assert PASSWORD not in result.output


def test_a_binding_that_cannot_be_removed_after_a_failed_read_back_is_reported(
    env: Env, tty: Tty, monkeypatch: pytest.MonkeyPatch
) -> None:
    tty(False)
    monkeypatch.setattr(auth_cli, "remove_binding", _failing_remove)
    env.config.write_text(
        _command_config("import sys; sys.exit(1)", "import sys; sys.stdin.read()"),
        encoding="utf-8",
    )
    result = env.run("auth", "set", "work", "--stdin", input=PASSWORD, memory=False)
    assert result.exit_code != 0
    assert "could not be removed" in result.output
    assert "mailferret doctor" in result.output
    assert PASSWORD not in result.output


def test_a_binding_that_cannot_be_removed_after_a_failed_bind_is_reported(
    env: Env, tty: Tty, monkeypatch: pytest.MonkeyPatch
) -> None:
    tty(True)
    monkeypatch.setattr(auth_cli, "remove_binding", _failing_remove)
    env.config.write_text(_command_config("", None), encoding="utf-8")
    env.data_dir.mkdir()
    result = env.run("auth", "set", "work", input="y\n", memory=False)
    assert result.exit_code != 0
    assert "could not be removed" in result.output
    assert "secret rule" in result.output


@pytest.mark.parametrize(
    ("raw", "reason"),
    [
        (b"", "it is empty"),
        (b"\n", "it is empty"),
        (b"a\nb\n", "it spans more than one line"),
        (b"pw\r\r\n", "it spans more than one line"),
        (b"a\x00b", "it contains a NUL byte"),
        (b"\xff\xfe", "it is not valid UTF-8"),
        (b"x" * 4096, "it is too long"),
        (b"x" * 5000, "it is too long"),
        (b"x" * 4096 + b"\xc3", "it is too long"),
    ],
)
def test_a_refused_stdin_secret_names_its_one_reason_and_never_the_secret(
    env: Env, tty: Tty, raw: bytes, reason: str
) -> None:
    tty(False)
    result = env.run("auth", "set", "work", "--stdin", input=raw)
    assert result.exit_code != 0
    assert f"that secret cannot be stored: {reason}; nothing stored" in result.output
    assert env.backend._store == {}
    for leaked in (raw.decode("utf-8", "replace"), repr(raw)):
        if len(leaked) > 3:
            assert leaked not in result.output


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        ("", "it is empty"),
        ("hunter-a\nhunter-b", "it spans more than one line"),
        ("hun\x00ter", "it contains a NUL byte"),
        ("hunter" + "x" * 4096, "it is too long"),
    ],
)
def test_a_refused_prompt_secret_names_its_one_reason_and_never_the_secret(
    env: Env, tty: Tty, monkeypatch: pytest.MonkeyPatch, answer: str, reason: str
) -> None:
    tty(True)
    monkeypatch.setattr("getpass.getpass", lambda prompt="": answer)
    result = env.run("auth", "set", "work")
    assert result.exit_code != 0
    assert f"that secret cannot be stored: {reason}; nothing stored" in result.output
    assert answer == "" or "hunter" not in result.output


def test_a_prompt_secret_without_a_utf8_form_is_named_as_such(
    env: Env, tty: Tty, monkeypatch: pytest.MonkeyPatch
) -> None:
    tty(True)
    answer = "hunter" + chr(0xDCFF)
    monkeypatch.setattr("getpass.getpass", lambda prompt="": answer)
    result = env.run("auth", "set", "work")
    assert result.exit_code != 0
    assert "that secret cannot be stored: it is not valid UTF-8; nothing stored" in result.output
    assert "hunter" not in result.output


def test_an_unknown_account_is_reported_before_the_channel_is_checked(env: Env, tty: Tty) -> None:
    tty(False)
    result = env.run("auth", "set", "nope")
    assert result.exit_code != 0
    assert "no such account" in result.output
    assert "not a terminal" not in result.output


def test_an_unknown_account_is_reported_before_the_agent_refusal(
    env: Env, tty: Tty, monkeypatch: pytest.MonkeyPatch
) -> None:
    tty(False)
    monkeypatch.setenv("CLAUDECODE", "1")
    result = env.run("auth", "set", "nope", "--stdin", input=PASSWORD + "\n")
    assert result.exit_code != 0
    assert "no such account" in result.output
    assert "agent sessions" not in result.output


def test_the_agent_refusal_names_the_variables_but_not_their_values(
    env: Env, tty: Tty, monkeypatch: pytest.MonkeyPatch
) -> None:
    tty(False)
    sentinel = "sentinel-value-7f3a"
    monkeypatch.setenv("CLAUDE_CODE_CHILD_SESSION", sentinel)
    result = env.run("auth", "set", "work", "--stdin", input=PASSWORD + "\n")
    assert result.exit_code != 0
    assert "agent sessions" in result.output
    assert "CLAUDECODE" in result.output
    assert "CLAUDE_CODE_CHILD_SESSION" in result.output
    assert "mailferret auth set work" in result.output
    assert sentinel not in result.output


def test_no_listed_summary_in_the_auth_help_is_truncated() -> None:
    result = CliRunner().invoke(main, ["auth", "--help"])
    assert result.exit_code == 0
    listed = result.output.partition("Commands:")[2]
    assert listed and "..." not in listed
    assert "Allow one more login for ACCOUNT." in result.output


def test_the_agent_refusal_without_an_account_does_not_name_auth_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CLAUDECODE", "1")
    with pytest.raises(click.ClickException) as raised:
        check_channel(True)
    assert "without --stdin" in raised.value.message
    assert "auth set" not in raised.value.message


def test_the_stdin_deadline_defaults_to_the_limits_constant() -> None:
    default = inspect.signature(auth_cli.read_stdin).parameters["timeout"].default
    assert default == AUTH_STDIN_SECONDS
