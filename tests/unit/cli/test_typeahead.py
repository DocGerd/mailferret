"""The discard of typed-ahead input in the shared confirm (T-31, L-103), on both platforms."""

from __future__ import annotations

import importlib
import sys
import types
from collections.abc import Callable

import click
import pytest

from mailferret.auth import AuthMarkers
from mailferret.credentials import EntryKey
from mailferret.limits import APPROVE_QUIET_SECONDS
from tests.unit.cli.conftest import HOST, LOGIN, Env
from tests.unit.cli.test_auth import _command_config

terminal = importlib.import_module("mailferret.cli.terminal")
KEY = EntryKey("work", LOGIN, HOST)

Tty = Callable[[bool], None]


def record(
    monkeypatch: pytest.MonkeyPatch, *, pending: bool = False, broken: str = ""
) -> list[object]:
    calls: list[object] = []

    def step(name: str) -> None:
        calls.append(name)
        if name == broken or f"{name}{calls.count(name)}" == broken:
            raise OSError

    def discard_pending_input() -> None:
        step("discard")

    def input_pending() -> bool:
        step("pending")
        return pending

    def question(prompt: str) -> str:
        calls.append("question")
        return "y"

    monkeypatch.setattr(terminal, "discard_pending_input", discard_pending_input)
    monkeypatch.setattr(terminal, "input_pending", input_pending)
    monkeypatch.setattr("time.sleep", lambda seconds: calls.append(seconds))
    monkeypatch.setattr("click.termui.visible_prompt_func", question)
    return calls


def test_the_order_around_the_quiet_time(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = record(monkeypatch)
    assert terminal.ask("Go?", lambda: calls.append("lead"))
    assert APPROVE_QUIET_SECONDS > 0
    assert calls == [
        "discard",
        "lead",
        APPROVE_QUIET_SECONDS,
        "pending",
        "discard",
        "question",
    ]


def test_input_in_the_quiet_time_is_refused_and_dropped(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = record(monkeypatch, pending=True)
    with pytest.raises(click.ClickException, match="input arrived"):
        terminal.confirm("Go?")
    assert calls == ["discard", APPROVE_QUIET_SECONDS, "pending", "discard"]


@pytest.mark.parametrize("broken", ["discard1", "discard2", "pending"])
def test_a_failed_discard_or_look_is_refused(monkeypatch: pytest.MonkeyPatch, broken: str) -> None:
    calls = record(monkeypatch, broken=broken)
    with pytest.raises(click.ClickException, match="cannot discard"):
        terminal.confirm("Go?")
    assert calls
    assert "question" not in calls


@pytest.mark.skipif(sys.platform == "win32", reason="termios")
def test_a_termios_error_is_a_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    import termios

    flushed: list[tuple[int, int]] = []

    class Stdin:
        def fileno(self) -> int:
            return 7

    def tcflush(fd: int, queue: int) -> None:
        flushed.append((fd, queue))
        raise termios.error(25, "not a terminal")

    monkeypatch.setattr("sys.stdin", Stdin())
    monkeypatch.setattr(termios, "tcflush", tcflush)
    with pytest.raises(click.ClickException, match="cannot discard"):
        terminal.confirm("Go?")
    assert flushed == [(7, termios.TCIFLUSH)]


class Console:
    """A stand-in for `msvcrt`: ``keys`` wait to be read; ``during_wait`` arrive in the sleep."""

    def __init__(self, keys: str, during_wait: str) -> None:
        self.keys = list(keys)
        self.during_wait = during_wait
        self.read: list[str] = []

    def module(self) -> types.ModuleType:
        module = types.ModuleType("msvcrt")

        def kbhit() -> bool:
            return bool(self.keys)

        def getwch() -> str:
            self.read.append(self.keys.pop(0))
            return self.read[-1]

        module.kbhit = kbhit  # type: ignore[attr-defined]
        module.getwch = getwch  # type: ignore[attr-defined]
        return module

    def sleep(self, seconds: float) -> None:
        self.keys += self.during_wait


@pytest.mark.parametrize("during_wait", ["", "y"])
def test_the_windows_console(monkeypatch: pytest.MonkeyPatch, during_wait: str) -> None:
    console = Console("y\r", during_wait)
    asked: list[str] = []

    def question(prompt: str) -> str:
        asked.append(prompt)
        assert not console.keys
        return "y"

    monkeypatch.setitem(sys.modules, "msvcrt", console.module())
    monkeypatch.setattr("time.sleep", console.sleep)
    monkeypatch.setattr("click.termui.visible_prompt_func", question)
    monkeypatch.setattr("sys.platform", "win32")
    if during_wait:
        with pytest.raises(click.ClickException, match="input arrived"):
            terminal.confirm("Go?")
    else:
        terminal.confirm("Go?")
    monkeypatch.undo()
    assert console.read == ["y", "\r", *during_wait]
    assert bool(asked) is not bool(during_wait)


def test_auth_retry_refuses_typed_ahead_input_and_keeps_the_marker(
    env: Env, tty: Tty, monkeypatch: pytest.MonkeyPatch
) -> None:
    tty(True)
    markers = AuthMarkers(env.data_dir)
    markers.record_rejected(KEY)
    calls = record(monkeypatch, pending=True)
    result = env.run("auth", "retry", "work", input="y\n")
    assert result.exit_code != 0
    assert "input arrived" in result.output
    assert "pending" in calls
    assert markers.blocked(KEY) == "rejected"


def test_the_bind_refuses_typed_ahead_input(
    env: Env, tty: Tty, monkeypatch: pytest.MonkeyPatch
) -> None:
    env.config.write_text(_command_config("print('stored-elsewhere')", None), encoding="utf-8")
    tty(True)
    markers = AuthMarkers(env.data_dir)
    markers.record_rejected(KEY)
    calls = record(monkeypatch, pending=True)
    result = env.run("auth", "set", "work", input="y\n", memory=False)
    assert result.exit_code != 0
    assert "input arrived" in result.output
    assert "pending" in calls
    assert markers.blocked(KEY) == "rejected"
