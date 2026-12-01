"""The IMAP verbs a read-only session may issue, shared by the tests that check the wire."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Final

from tests.support.imap_fake import Command

READ_VERBS: Final = frozenset(
    {"CAPABILITY", "LOGIN", "LIST", "STATUS", "EXAMINE", "UID", "LOGOUT", "NOOP"}
)
UID_READ: Final = frozenset({"SEARCH", "SORT", "FETCH", "THREAD"})


def assert_read_only(commands: Iterable[Command]) -> None:
    for command in commands:
        assert command.verb in READ_VERBS, command.verb
        if command.verb == "UID":
            assert command.sub in UID_READ, command.sub
