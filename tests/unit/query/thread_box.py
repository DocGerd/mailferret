"""A fake mailbox for ``get_thread``: HEADER.FIELDS sections, UID SEARCH, and a scripted THREAD."""

from __future__ import annotations

import itertools
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from mailferret.query import Deadline, ThreadResult
from tests.support.imap_fake import Command, FakeImapServer, Part
from tests.unit.query.mailbox import Msg
from tests.unit.query.message_box import MessageBox, Stored

_UIDS = re.compile(r"\bUID FETCH ([0-9,]+) ")
_NAMES = re.compile(r"HEADER\.FIELDS \(([^)]*)\)")
_TERMS = re.compile(r"HEADER (\S+) \{\d+\+?\}<lit>")
_LITERAL = "<literal "


def mail(
    uid: int,
    mid: str | None = None,
    refs: str | None = None,
    reply: str | None = None,
    subject: str = "Topic",
) -> Stored:
    lines = [f"Subject: {subject}", "From: Alice <alice@example.com>", "To: bob@example.com"]
    if mid is not None:
        lines.append(f"Message-ID: {mid}")
    if refs is not None:
        lines.append(f"References: {refs}")
    if reply is not None:
        lines.append(f"In-Reply-To: {reply}")
    return Stored(uid, header=("\r\n".join(lines) + "\r\n\r\n").encode(), structure=None)


@dataclass
class ThreadBox(MessageBox):
    """``answer`` is the reply to every ``UID THREAD``; ``threads`` records their lines."""

    answer: Sequence[Part] = field(default_factory=lambda: ["{tag} OK done\r\n"])
    threads: list[str] = field(default_factory=list)
    server: FakeImapServer | None = None

    def install(self, server: FakeImapServer) -> None:
        super().install(server)
        self.server = server
        server.on("UID THREAD", self._thread)

    def _search(self, cmd: Command, verb: str) -> Sequence[Part]:
        """Like a server: a message matches if any HEADER term is a substring of that header."""
        assert self.server is not None
        names = _TERMS.findall(cmd.line)
        wire = self.server.wire_of(cmd.conn)
        values = [w.split(">", 1)[1].lower() for w in wire if w.startswith(_LITERAL)]
        terms = list(
            zip((n.lower() for n in names), values[len(values) - len(names) :], strict=True)
        )
        outer = self.matches
        self.matches = lambda uid, line: outer(uid, line) and self._hit(uid, terms)
        try:
            return super()._search(cmd, verb)
        finally:
            self.matches = outer

    def _hit(self, uid: int, terms: list[tuple[str, str]]) -> bool:
        if uid not in self.stored:
            return True
        lines = (
            self.stored[uid].header.decode("latin-1").lower().replace("\r\n ", " ").split("\r\n")
        )
        heads = [h.split(":", 1) for h in lines if ":" in h]
        return any(value in v for name, value in terms for k, v in heads if k == name)

    def _thread(self, cmd: Command) -> Sequence[Part]:
        self.threads.append(cmd.line)
        return self.answer

    def _fetch(self, cmd: Command) -> Sequence[Part]:
        self.fetch_lines.append(cmd.line)
        found = _UIDS.search(cmd.line)
        assert found is not None
        parts: list[Part] = []
        for uid in (int(u) for u in found[1].split(",")):
            if uid in self.stored:
                parts.extend(self._answer(self.stored[uid], cmd.line))
        return [*parts, "{tag} OK done\r\n"]

    @staticmethod
    def _section(msg: Stored, name: str) -> bytes:
        found = _NAMES.search(name)
        if found is None:
            return MessageBox._section(msg, name)
        wanted = {n.strip('"').lower().encode() for n in found[1].split()}
        kept = [h for h in msg.header.split(b"\r\n") if h.split(b":", 1)[0].lower() in wanted]
        return b"".join(h + b"\r\n" for h in kept) + b"\r\n"


def build_thread_box(*messages: Stored, uidvalidity: int = 7) -> ThreadBox:
    return ThreadBox(
        {m.uid: Msg(m.uid) for m in messages},
        uidvalidity=uidvalidity,
        stored={m.uid: m for m in messages},
    )


A, B, C, D = "<a@example.com>", "<b@example.com>", "<c@example.com>", "<d@example.com>"
CHAIN = (
    mail(1, A),
    mail(2, B, refs=A, reply=A),
    mail(3, C, refs=f"{A} {B}", reply=B),
    mail(4, D),
)
Run = Callable[..., ThreadResult]


def deadline_after(checks: int) -> Deadline:
    """A deadline that becomes near at the ``checks``-th ``near()`` call, whatever the time."""
    ticks = itertools.count()
    return Deadline(float(checks), lambda: float(next(ticks)), margin=0.0)


def uids(result: ThreadResult) -> list[int]:
    return [m.uid for m in result.messages]


def parents(result: ThreadResult) -> dict[int, int | None]:
    return {m.uid: m.parent_uid for m in result.messages}


def kinds(result: ThreadResult) -> set[str]:
    return {n.kind for n in result.notes}


def assert_read_only(server: FakeImapServer, box: ThreadBox) -> None:
    for command in server.commands:
        assert command.verb in {"CAPABILITY", "LOGIN", "LIST", "EXAMINE", "UID", "LOGOUT", "NOOP"}
        assert command.verb != "UID" or command.sub in {"SEARCH", "THREAD", "FETCH"}
    assert box.fetch_lines
    for line in box.fetch_lines:
        assert "BODY[" not in line and "STORE" not in line and "BODY.PEEK[" in line
