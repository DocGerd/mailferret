"""A scripted mailbox behind the fake IMAP server: LIST, STATUS, EXAMINE, SEARCH, SORT, FETCH."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from tests.support.imap_fake import Command, FakeImapServer, Part

OK = "{tag} OK done\r\n"
_RANGE = re.compile(r"\bUID (\d+):(\d+)")
_SET = re.compile(r"UID FETCH ([0-9,:*]+) ")
_FIELDS = re.compile(r"BODY\.PEEK\[(HEADER\.FIELDS \(([^)]*)\))\]")
STRUCTURE = '("TEXT" "PLAIN" ("CHARSET" "UTF-8") NIL NIL "7BIT" 10 1 NIL NIL NIL NIL)'
ATTACHED = (
    '(("TEXT" "PLAIN" ("CHARSET" "UTF-8") NIL NIL "7BIT" 10 1 NIL NIL NIL NIL)'
    '("APPLICATION" "PDF" ("NAME" "a.pdf") NIL NIL "BASE64" 100 NIL '
    '("ATTACHMENT" ("FILENAME" "a.pdf")) NIL NIL) "MIXED" ("BOUNDARY" "b") NIL NIL NIL)'
)


@dataclass
class Msg:
    uid: int
    headers: bytes = b""
    structure: str = STRUCTURE
    subject: str = "Subject"


@dataclass
class FakeMailbox:
    messages: dict[int, Msg]
    uidvalidity: int = 7
    uidnext: int | None = None
    folders: Sequence[str] = ("INBOX",)
    matches: Callable[[int, str], bool] = lambda uid, line: True
    search_lines: list[int] = field(default_factory=list)
    searches: list[str] = field(default_factory=list)
    fetches: list[list[int]] = field(default_factory=list)
    fetch_lines: list[str] = field(default_factory=list)

    def install(self, server: FakeImapServer) -> None:
        server.on("LIST", self._list)
        server.on("STATUS", self._status)
        server.on("EXAMINE", self._examine)
        server.on("UID SEARCH", lambda c: self._search(c, "SEARCH"))
        server.on("UID SORT", lambda c: self._search(c, "SORT"))
        server.on("UID FETCH", self._fetch)

    def _list(self, cmd: Command) -> Sequence[Part]:
        lines = [f'* LIST (\\HasNoChildren) "/" "{name}"\r\n' for name in self.folders]
        return [*lines, OK]

    def _status(self, cmd: Command) -> Sequence[Part]:
        name = cmd.line.split(" ", 3)[2].strip('"')
        return [f'* STATUS "{name}" (MESSAGES {len(self.messages)} UNSEEN 1)\r\n', OK]

    def _examine(self, cmd: Command) -> Sequence[Part]:
        top = max(self.messages, default=0) + 1 if self.uidnext is None else self.uidnext
        return [
            f"* {len(self.messages)} EXISTS\r\n* OK [UIDVALIDITY {self.uidvalidity}] ok\r\n"
            f"* OK [UIDNEXT {top}] ok\r\n",
            "{tag} OK [READ-ONLY] done\r\n",
        ]

    def _search(self, cmd: Command, verb: str) -> Sequence[Part]:
        self.searches.append(cmd.line)
        found = _RANGE.search(cmd.line)
        lo, hi = (int(found[1]), int(found[2])) if found else (1, 2**32 - 1)
        uids = sorted(u for u in self.messages if lo <= u <= hi and self.matches(u, cmd.line))
        if verb == "SORT" and "(REVERSE " in cmd.line.upper():
            uids.reverse()
        line = f"* {verb}" + "".join(f" {u}" for u in uids) + "\r\n"
        self.search_lines.append(len(line) - 2)
        return [line, OK]

    def _fetch(self, cmd: Command) -> Sequence[Part]:
        self.fetch_lines.append(cmd.line)
        wanted = _SET.search(cmd.line)
        assert wanted is not None
        uids = [int(u) for u in wanted[1].split(",")]
        self.fetches.append(uids)
        parts: list[Part] = []
        for uid in uids:
            msg = self.messages.get(uid)
            if msg is None:
                continue
            parts.extend(self._one(msg, cmd.line))
        return [*parts, OK]

    def _one(self, msg: Msg, line: str) -> list[Part]:
        head = f"* {msg.uid} FETCH (UID {msg.uid}"
        if "FLAGS" in line:
            head += " FLAGS (\\Seen)"
        if "INTERNALDATE" in line:
            head += ' INTERNALDATE "01-Jan-2024 10:00:00 +0000"'
        if "RFC822.SIZE" in line:
            head += " RFC822.SIZE 1234"
        if "ENVELOPE" in line:
            head += (
                f' ENVELOPE ("Mon, 1 Jan 2024 10:00:00 +0000" "{msg.subject}" '
                '(("Alice" NIL "alice" "example.com")) NIL NIL '
                '(("Bob" NIL "bob" "example.com")) NIL NIL NIL "<id@example.com>")'
            )
        if "BODYSTRUCTURE" in line:
            head += f" BODYSTRUCTURE {msg.structure}"
        found = _FIELDS.search(line)
        if found is None:
            return [head + ")\r\n"]
        names = {n.strip('"').lower().encode() for n in found[2].split()}
        kept = [h for h in msg.headers.split(b"\r\n") if h and h.split(b":", 1)[0].lower() in names]
        block = b"".join(h + b"\r\n" for h in kept) + b"\r\n"
        return [
            head.encode()
            + b" BODY["
            + found[1].encode()
            + b"] {%d}\r\n" % len(block)
            + block
            + b")\r\n"
        ]
