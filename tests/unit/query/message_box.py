"""A fake mailbox that answers the ``get_message`` FETCH items: summary, sections and ranges."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from tests.support.imap_fake import Command, Part
from tests.unit.query.mailbox import FakeMailbox, Msg

HTML = '("TEXT" "HTML" ("CHARSET" "UTF-8") NIL NIL "7BIT" {size} 1 NIL NIL NIL NIL)'
HEADER = b"From: Alice <alice@example.com>\r\nTo: bob@example.com\r\nSubject: Hello\r\n\r\n"

_SUMMARY = re.compile(r"\bUID FETCH (\d+) ")
_SECTION = re.compile(r"BODY\.PEEK\[([^\]]*)\](?:<(\d+)\.(\d+)>)?")

Hook = Callable[[Command], Sequence[Part] | None]


def plain(size: int, charset: str = "UTF-8", encoding: str = "7BIT") -> str:
    return f'("TEXT" "PLAIN" ("CHARSET" "{charset}") NIL NIL "{encoding}" {size} 1 NIL NIL NIL NIL)'


def html(size: int) -> str:
    return HTML.format(size=size)


def wire(node: object) -> str:
    """A parsed BODYSTRUCTURE node (tests/fixtures/mime_generators) as IMAP text."""
    if node is None:
        return "NIL"
    if isinstance(node, bytes):
        return '"' + node.decode("ascii") + '"'
    if isinstance(node, int):
        return str(node)
    if isinstance(node, list):
        return "".join(wire(n) for n in node)
    assert isinstance(node, tuple)
    return "(" + " ".join(wire(n) for n in node) + ")"


def alternative(first: str, second: str) -> str:
    return f'({first}{second} "ALTERNATIVE" ("BOUNDARY" "b") NIL NIL NIL)'


@dataclass
class Stored:
    uid: int
    header: bytes = HEADER
    structure: str | None = None
    parts: dict[str, bytes] = field(default_factory=dict)
    raw: bytes | None = None
    size: int | None = None
    flags: str = "()"
    ignore_range: bool = False
    tight: bool = False


@dataclass
class MessageBox(FakeMailbox):
    stored: dict[int, Stored] = field(default_factory=dict)
    hook: Hook | None = None

    def _fetch(self, cmd: Command) -> Sequence[Part]:
        self.fetch_lines.append(cmd.line)
        if self.hook is not None and (scripted := self.hook(cmd)) is not None:
            return scripted
        found = _SUMMARY.search(cmd.line)
        assert found is not None
        msg = self.stored.get(int(found[1]))
        if msg is None:
            return ["{tag} OK done\r\n"]
        return [*self._answer(msg, cmd.line), "{tag} OK done\r\n"]

    def _answer(self, msg: Stored, line: str) -> list[Part]:
        head = f"* {msg.uid} FETCH (UID {msg.uid}"
        if "RFC822.SIZE" in line:
            size = msg.size if msg.size is not None else len(msg.raw or b"")
            head += f" RFC822.SIZE {size}"
        if "FLAGS" in line:
            head += f" FLAGS {msg.flags}"
        if "INTERNALDATE" in line:
            head += ' INTERNALDATE "01-Jan-2024 10:00:00 +0000"'
        if "BODYSTRUCTURE" in line and msg.structure is not None:
            head += f" BODYSTRUCTURE {msg.structure}"
        out: bytes = head.encode()
        for section in _SECTION.finditer(line):
            name, start, length = section[1], section[2], section[3]
            data = self._section(msg, name)
            key = f"BODY[{name}]"
            if start is not None:
                begin = int(start)
                if not msg.ignore_range:
                    data = data[begin : begin + int(length)]
                key += f"<{begin}>"
            gap = "" if msg.tight and start is not None else " "
            out += f" {key}{gap}{{{len(data)}}}\r\n".encode() + data
        return [out + b")\r\n"]

    @staticmethod
    def _section(msg: Stored, name: str) -> bytes:
        if name == "HEADER":
            return msg.header
        if name == "":
            return msg.raw or b""
        return msg.parts[name]


def build(*messages: Stored, uidvalidity: int = 7) -> MessageBox:
    return MessageBox(
        {m.uid: Msg(m.uid) for m in messages},
        uidvalidity=uidvalidity,
        stored={m.uid: m for m in messages},
    )
