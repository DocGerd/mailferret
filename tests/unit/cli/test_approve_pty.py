"""`approve` on a real pseudo-terminal: only an answer typed after the question counts (T-31)."""

from __future__ import annotations

import os
import select
import subprocess
import sys
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from mailferret.approval import ApprovalStore, Proposal

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX pseudo-terminal")

PID = "0123456789abcdef"
QUESTION = b"[y/N]: "
SUMMARY_END = b"count 1\r\n"
# Long enough that a loaded machine still answers inside the window.
WIDE_WINDOW = "5"
DRIVER = """
import sys
from pathlib import Path
from mailferret.cli import main, terminal
from mailferret.cli.context import Deps

data, window, proposal = sys.argv[1:]
if window:
    terminal.APPROVE_QUIET_SECONDS = float(window)
main(["approve", proposal], obj=Deps(Path(data)))
"""


class Terminal:
    def __init__(self, data: Path) -> None:
        import termios

        self.data = data
        self.master, self.slave = os.openpty()
        termios.tcsetwinsize(self.slave, (50, 200))
        self.output = b""
        self.process: subprocess.Popen[bytes] | None = None

    def start(self, window: str = "", stdout: int | None = None, stderr: int | None = None) -> None:
        self.process = subprocess.Popen(  # noqa: S603
            [sys.executable, "-c", DRIVER, str(self.data), window, PID],
            stdin=self.slave,
            stdout=self.slave if stdout is None else stdout,
            stderr=self.slave if stderr is None else stderr,
        )
        os.close(self.slave)
        self.slave = -1

    def send(self, keys: bytes) -> None:
        os.write(self.master, keys)

    def _read(self, deadline: float) -> bool:
        ready = select.select([self.master], [], [], max(0.0, deadline - time.monotonic()))[0]
        assert ready, f"timed out after {self.output!r}"
        try:
            chunk = os.read(self.master, 4096)
        except OSError:  # EIO: the child is gone
            return False
        self.output += chunk
        return bool(chunk)

    def expect(self, needle: bytes, after: bytes = b"") -> None:
        deadline = time.monotonic() + 30
        while needle not in (self.output.partition(after)[2] if after else self.output):
            assert self._read(deadline), f"ended without {needle!r}: {self.output!r}"

    def finish(self) -> int:
        deadline = time.monotonic() + 30
        while self._read(deadline):
            pass
        assert self.process is not None
        return self.process.wait(timeout=30)

    def close(self) -> None:
        if self.process is not None and self.process.poll() is None:
            self.process.kill()
            self.process.wait()
        for fd in (self.master, self.slave):
            if fd >= 0:
                os.close(fd)

    def decision(self) -> str | None:
        stored = ApprovalStore(self.data / "approvals").read_decision(PID)
        return None if stored is None else stored.decision.decision


@pytest.fixture
def pty(tmp_path: Path) -> Iterator[Terminal]:
    data = tmp_path / "data"
    created = datetime.now(UTC).replace(microsecond=0)
    ApprovalStore(data / "approvals").write_proposal(
        Proposal(
            PID,
            "move",
            "work",
            created,
            created + timedelta(minutes=5),
            {"folders": [{"role": "source", "name": "INBOX"}], "count": 1},
            {},
        )
    )
    terminal = Terminal(data)
    yield terminal
    terminal.close()


def test_an_answer_after_the_question_approves(pty: Terminal) -> None:
    pty.start()
    pty.expect(QUESTION)
    pty.send(b"y\n")
    assert pty.finish() == 0, pty.output
    assert pty.decision() == "approved"


def test_an_answer_sent_before_the_command_starts_is_discarded(pty: Terminal) -> None:
    pty.send(b"y\n")
    pty.start()
    pty.expect(QUESTION)
    pty.send(b"\n")
    assert pty.finish() == 0, pty.output
    assert pty.decision() == "declined"


def test_an_answer_inside_the_quiet_window_refuses(pty: Terminal) -> None:
    pty.start(WIDE_WINDOW)
    # The summary is printed between the first discard and the wait.
    pty.expect(SUMMARY_END)
    pty.send(b"y\n")
    assert pty.finish() != 0
    assert b"input arrived before the question" in pty.output
    assert QUESTION not in pty.output
    assert pty.decision() is None


def test_an_unfinished_answer_cannot_be_completed_by_a_later_enter(pty: Terminal) -> None:
    pty.start(WIDE_WINDOW)
    pty.expect(SUMMARY_END)
    pty.send(b"y")
    pty.expect(b"y", after=SUMMARY_END)  # the echo: the terminal holds it
    assert QUESTION not in pty.output
    pty.expect(QUESTION)
    pty.send(b"\n")
    assert pty.finish() == 0, pty.output
    assert pty.decision() == "declined"


def test_a_second_terminal_on_stdout_is_refused(pty: Terminal) -> None:
    import termios

    other, other_slave = os.openpty()
    try:
        termios.tcsetwinsize(other_slave, (50, 200))
        pty.start(stdout=other_slave)
        assert pty.finish() != 0
        assert b"stdin and stdout are different terminals" in pty.output
        assert QUESTION not in pty.output
        assert not select.select([other], [], [], 0)[0], os.read(other, 4096)
        assert pty.decision() is None
    finally:
        os.close(other)
        os.close(other_slave)


def test_redirecting_stderr_hides_neither_the_display_nor_the_question(pty: Terminal) -> None:
    pty.start(stderr=subprocess.DEVNULL)
    pty.expect(SUMMARY_END)
    pty.expect(QUESTION, after=SUMMARY_END)
    pty.send(b"maybe\n")
    pty.expect(QUESTION, after=b"invalid input")
    pty.send(b"y\n")
    assert pty.finish() == 0, pty.output
    assert pty.decision() == "approved"
