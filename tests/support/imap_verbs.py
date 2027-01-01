"""The IMAP verbs a session may issue, shared by the tests that check the wire."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Final

from tests.support.imap_fake import Command

READ_VERBS: Final = frozenset(
    {"CAPABILITY", "LOGIN", "LIST", "LSUB", "STATUS", "EXAMINE", "UID", "LOGOUT", "NOOP"}
)
UID_READ: Final = frozenset({"SEARCH", "SORT", "FETCH", "THREAD"})
WRITE_VERBS: Final = frozenset({"CREATE", "DELETE", "RENAME", "SUBSCRIBE", "UNSUBSCRIBE"})
UID_WRITE: Final = frozenset({"MOVE", "COPY", "STORE", "EXPUNGE"})


def write_lines(commands: Iterable[Command]) -> list[str]:
    """Every ``SELECT`` and write command of a wire log, without its tag."""
    return [
        command.line.split(" ", 1)[1]
        for command in commands
        if command.verb in WRITE_VERBS | {"SELECT"}
        or (command.verb == "UID" and command.sub in UID_WRITE)
    ]


def assert_read_only(commands: Iterable[Command]) -> None:
    for command in commands:
        assert command.verb in READ_VERBS, command.verb
        if command.verb == "UID":
            assert command.sub in UID_READ, command.sub
