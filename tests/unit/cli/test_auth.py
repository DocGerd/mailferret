"""`auth set` and `auth retry` (T-01, T-02, T-03, T-11, T-16, T-20)."""

from __future__ import annotations

import io
import json
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from mailferret.auth import AuthMarkers
from mailferret.credentials import EntryKey
from mailferret.credentials.bindings import check_binding
from tests.unit.cli.conftest import CONFIG, HOST, LOGIN, PASSWORD, Env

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


def test_a_get_only_bind_is_refused_off_a_tty_though_the_confirmation_would_pass(
    env: Env, tty: Tty
) -> None:
    """`--stdin` is the only way past the channel check off a TTY; `y` is a valid answer."""
    env.config.write_text(_command_config("print('stored-elsewhere')", None), encoding="utf-8")
    markers = AuthMarkers(env.data_dir)
    markers.record_rejected(KEY)
    tty(False)
    result = env.run("auth", "set", "work", "--stdin", input="y\n", memory=False)
    assert result.exit_code != 0
    assert "not a terminal" in result.output
    assert markers.blocked(KEY) == "rejected"
    assert not check_binding(env.data_dir, KEY)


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
