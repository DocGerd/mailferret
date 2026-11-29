"""A fake mailbox that answers both the search and alias scans and the message FETCH items."""

from __future__ import annotations

from collections.abc import Sequence

from tests.support.imap_fake import Command, Part
from tests.unit.query.mailbox import FakeMailbox, Msg
from tests.unit.query.message_box import MessageBox, Stored

_FROM = '(("Alice" NIL "alice" "example.com"))'
_TO = '(("Bob" NIL "bob" "example.com"))'


class Box(MessageBox):
    """``sender`` and ``recipient`` are ENVELOPE address lists in IMAP syntax."""

    sender: str = _FROM
    recipient: str = _TO

    def _fetch(self, cmd: Command) -> Sequence[Part]:
        if "ENVELOPE" in cmd.line or "HEADER.FIELDS" in cmd.line:
            parts = FakeMailbox._fetch(self, cmd)
            return [
                p.replace(_FROM, self.sender).replace(_TO, self.recipient)
                if isinstance(p, str)
                else p
                for p in parts
            ]
        return MessageBox._fetch(self, cmd)


def box(
    *stored: Stored,
    subject: str = "Subject",
    headers: bytes = b"",
    uidvalidity: int = 7,
    sender: str = _FROM,
    recipient: str = _TO,
) -> Box:
    made = Box(
        {
            m.uid: Msg(m.uid, headers=headers, structure=m.structure or "NIL", subject=subject)
            for m in stored
        },
        uidvalidity=uidvalidity,
        stored={m.uid: m for m in stored},
    )
    made.sender, made.recipient = sender, recipient
    return made
