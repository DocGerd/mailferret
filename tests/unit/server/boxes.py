"""A fake mailbox that answers both the search and alias scans and the message FETCH items."""

from __future__ import annotations

from collections.abc import Sequence

from tests.support.imap_fake import Command, Part
from tests.unit.query.mailbox import FakeMailbox, Msg
from tests.unit.query.message_box import MessageBox, Stored


class Box(MessageBox):
    def _fetch(self, cmd: Command) -> Sequence[Part]:
        if "ENVELOPE" in cmd.line or "HEADER.FIELDS" in cmd.line:
            return FakeMailbox._fetch(self, cmd)
        return MessageBox._fetch(self, cmd)


def box(
    *stored: Stored, subject: str = "Subject", headers: bytes = b"", uidvalidity: int = 7
) -> Box:
    return Box(
        {
            m.uid: Msg(m.uid, headers=headers, structure=m.structure or "NIL", subject=subject)
            for m in stored
        },
        uidvalidity=uidvalidity,
        stored={m.uid: m for m in stored},
    )
