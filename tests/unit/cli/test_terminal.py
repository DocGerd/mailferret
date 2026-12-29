from __future__ import annotations

from collections.abc import Callable

import click
import pytest

from mailferret.cli import terminal


def refusal(call: Callable[[], None]) -> str:
    with pytest.raises(click.ClickException) as caught:
        call()
    return caught.value.message


@pytest.mark.parametrize(
    ("name", "value"), [("CLAUDECODE", "1"), ("CLAUDE_CODE_CHILD_SESSION", "")]
)
def test_agent_variable_refused_before_tty(
    monkeypatch: pytest.MonkeyPatch, tty: Callable[[bool], None], name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)
    tty(False)
    assert terminal.under_agent()
    assert refusal(terminal.require_terminal) == (
        "refused inside Claude Code; run this in your own terminal"
    )


def test_claudecode_other_value_is_not_an_agent(
    monkeypatch: pytest.MonkeyPatch, tty: Callable[[bool], None]
) -> None:
    monkeypatch.setenv("CLAUDECODE", "0")
    tty(True)
    assert not terminal.under_agent()
    terminal.require_terminal()


def test_off_tty_refused(tty: Callable[[bool], None]) -> None:
    tty(False)
    assert refusal(terminal.require_terminal) == (
        "stdin is not a terminal; run this in your own terminal"
    )


@pytest.mark.parametrize(("answer", "confirmed"), [("y\n", True), ("n\n", False), ("\n", False)])
def test_confirm(
    monkeypatch: pytest.MonkeyPatch, tty: Callable[[bool], None], answer: str, confirmed: bool
) -> None:
    tty(True)
    monkeypatch.setattr("click.termui.visible_prompt_func", lambda _p: answer.strip())
    if confirmed:
        terminal.confirm("Go?")
    else:
        assert refusal(lambda: terminal.confirm("Go?")) == "nothing changed"
