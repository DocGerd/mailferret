"""The scripted mailbox of the write tests, and an ``Engine`` wired to it.

``Box`` is a stateful IMAP server on ``tests.support.imap_fake``: LIST (plain and
``RETURN (SPECIAL-USE)``), NAMESPACE, STATUS, SELECT, EXAMINE, UID SEARCH, UID FETCH,
UID MOVE/COPY/STORE/EXPUNGE, CREATE, DELETE, RENAME, SUBSCRIBE, UNSUBSCRIBE, LSUB.

- State: ``box.add(name, ...)``, ``box.folders``, ``box.namespaces``, ``box.raw_list``,
  ``box.server.capabilities``.
- A folder's ``delimiter`` (None is ``NIL``) and ``plain`` attributes (plain LIST only) can be
  set on it; ``box.pending(command)`` counts the faults not yet used.
- ``box.fail(command, kind)``: ``no``, ``bad``, ``drop_before`` (nothing done),
  ``drop_during`` (done, no tagged answer), ``drop_after`` (done and answered, then dropped),
  ``stall``. ``command`` is ``"UID MOVE"``, ``"CREATE"``, ``"STATUS"``, ...
- ``box.before(command, call)``: ``call()`` runs before the server acts on the command.
- ``box.script(command, reply)``: replace the answer, parts as in ``imap_fake``.
- ``box.copyuid``: ``normal``, ``absent``, ``short``, ``malformed``, ``repeated``, ``huge``,
  or a function of ``(uidvalidity, sources, targets)`` giving the code's text.
- ``CREATE ... (USE (\\Attr))`` is ``BAD`` unless ``CREATE-SPECIAL-USE`` is advertised; the
  attribute shows only in ``RETURN (SPECIAL-USE)``, and ``box.ignore_use`` drops it.
- ``box.move_only = n``: UID MOVE moves the first ``n`` UIDs and answers NO.
- ``RENAME`` is RFC 3501's: the folders below go along, missing parents are created, ``INBOX``
  gives its mail away, subscriptions stay. ``box.subscribed`` is what ``LSUB`` shows, listed
  or not.
- ``box.rename_leaves``: old names that stay (all of them: an OK that renames nothing).
- ``box.rename_says_no``: the answer is NO after the rename was done.
- ``box.rename_third_name``: takes the place of the asked target.
- ``box.rename_unselectable``: the new names are listed ``\\Noselect``.
- ``box.rename_creates_parents = False``: no missing parent is created.
- ``box.subscriptions``: ``kept``; ``moved`` (``RENAME`` takes them along); ``refused``
  (``SUBSCRIBE`` and ``UNSUBSCRIBE`` answer NO).

``Harness`` builds an engine with injected clocks and timers and the real ``connect_write``.
No write module is imported here: the caller passes ``write_package()``'s namespace.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal, Self

from imapclient.imap_utf7 import decode as decode_utf7
from imapclient.imap_utf7 import encode as encode_utf7

from mailferret.approval import ApprovalStore, AuditLog, DecisionRecord
from mailferret.imap import TlsMode, connect
from mailferret.limits import Limits
from mailferret.query.deadline import Deadline
from tests.support.imap_fake import (
    Close,
    Command,
    FakeImapServer,
    Part,
    Stall,
    TlsMaterial,
)

HOST = "127.0.0.1"
ACCOUNT = "work"
USER = "user@example.com"
CAPABILITIES = ("IMAP4rev1", "UIDPLUS", "MOVE", "NAMESPACE", "SPECIAL-USE")
FAULTS = ("no", "bad", "drop_before", "drop_during", "drop_after", "stall")

_TOKEN = re.compile(r'"((?:[^"\\]|\\.)*)"|([^ "()]+|\([^)]*\))')
_CREATE_USE = re.compile(r"(.*) \(USE \((\\\w+)\)\)")
_OK = "{tag} OK done\r\n"
_VERBS = (
    "LOGIN LOGOUT LIST LSUB NAMESPACE STATUS SELECT EXAMINE UID "
    "CREATE DELETE RENAME SUBSCRIBE UNSUBSCRIBE"
)
# What ``fail``, ``before`` and ``script`` can act on.
COMMANDS = frozenset(_VERBS.split()) - {"UID"} | {
    f"UID {sub}" for sub in ("SEARCH", "FETCH", "MOVE", "COPY", "STORE", "EXPUNGE")
}


@dataclass
class Message:
    subject: str = "Hello"
    sender: str = "sender@example.com"
    size: int = 100
    flags: set[str] = field(default_factory=set)


@dataclass
class Folder:
    name: str
    attributes: tuple[str, ...] = ()
    special: tuple[str, ...] = ()
    """Shown only in ``RETURN (SPECIAL-USE)``."""
    uidvalidity: int = 1
    uidnext: int = 1
    messages: dict[int, Message] = field(default_factory=dict)
    delimiter: str | None = "/"
    plain: tuple[str, ...] = ()


def _args(text: str) -> list[str]:
    return [
        re.sub(r"\\(.)", r"\1", quoted) if atom == "" else atom
        for quoted, atom in _TOKEN.findall(text)
    ]


def _name(wire: str) -> str:
    return str(decode_utf7(wire.encode("latin-1")))


def quoted(name: str) -> str:
    wire = encode_utf7(name).decode("ascii")
    return '"' + wire.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _uid_set(text: str, known: Sequence[int]) -> list[int]:
    top = max(known, default=0)
    found: set[int] = set()
    for part in text.split(","):
        first, _, last = part.partition(":")
        low = top if first == "*" else int(first)
        high = low if not last else top if last == "*" else int(last)
        found.update(uid for uid in known if min(low, high) <= uid <= max(low, high))
    return sorted(found)


def _join(uids: Sequence[int]) -> str:
    return ",".join(map(str, uids))


class Box:
    def __init__(
        self, tls: TlsMaterial, *, capabilities: Sequence[str] = CAPABILITIES, delimiter: str = "/"
    ) -> None:
        self.tls = tls
        self.delimiter = delimiter
        self.server = FakeImapServer(tls=tls, implicit_tls=True, capabilities=list(capabilities))
        self.folders: dict[str, Folder] = {}
        self.subscribed: set[str] = set()
        self.raw_list: list[bytes] = []
        self.namespaces: tuple[list[tuple[str, str]] | None, ...] = (
            [("", delimiter)],
            None,
            None,
        )
        self.copyuid: str | Callable[[int, list[int], list[int]], str] = "normal"
        self.move_only: int | None = None
        self.ignore_use = False
        self.read_only: set[str] = set()
        self.rename_leaves: set[str] = set()
        self.rename_says_no = False
        self.rename_third_name: str | None = None
        self.rename_unselectable = False
        self.rename_creates_parents = True
        self.subscriptions: Literal["kept", "moved", "refused"] = "kept"
        self._faults: dict[str, list[tuple[str, str | None]]] = {}
        self._hooks: dict[str, list[Callable[[], None]]] = {}
        self._scripts: dict[str, Sequence[Part]] = {}
        self._selected: dict[int, str] = {}
        self._validity = 1
        self.add("INBOX")
        for verb in _VERBS.split():
            self.server.on(verb, self._handle)

    def __enter__(self) -> Self:
        self.server.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.server.stop()

    # -- state -----------------------------------------------------------------------------

    def add(
        self,
        name: str,
        *attributes: str,
        special: Sequence[str] = (),
        messages: int = 0,
    ) -> Folder:
        self._validity += 1
        folder = Folder(name, attributes, tuple(special), self._validity, delimiter=self.delimiter)
        for _ in range(messages):
            self.deliver(folder, Message())
        self.folders[name] = folder
        return folder

    def deliver(self, folder: Folder | str, message: Message) -> int:
        if isinstance(folder, str):
            folder = self.folders[folder]
        uid, folder.uidnext = folder.uidnext, folder.uidnext + 1
        folder.messages[uid] = message
        return uid

    def recreate(self, name: str) -> None:
        """The same name with a new UIDVALIDITY."""
        old = self.folders[name]
        self.add(name, *old.attributes, special=old.special)

    def uids(self, name: str) -> list[int]:
        return sorted(self.folders[name].messages)

    # -- injection -------------------------------------------------------------------------

    def fail(self, command: str, kind: str, *, code: str | None = None, after: int = 0) -> None:
        """Fail the next ``command``, or the one after ``after`` good ones."""
        assert kind in FAULTS, kind
        assert command in COMMANDS, command
        self._faults.setdefault(command, []).extend([("", None)] * after + [(kind, code)])

    def pending(self, command: str) -> int:
        return len(self._faults.get(command, ()))

    def before(self, command: str, call: Callable[[], None]) -> None:
        assert command in COMMANDS, command
        self._hooks.setdefault(command, []).append(call)

    def script(self, command: str, reply: Sequence[Part]) -> None:
        assert command in COMMANDS, command
        self._scripts[command] = reply

    def commands(self, conn: int | None = None) -> list[str]:
        """The command lines without tags, of all connections or one."""
        return [
            c.line.split(" ", 1)[1] for c in self.server.commands if conn is None or c.conn == conn
        ]

    def writes(self) -> list[str]:
        verbs = ("UID MOVE", "UID COPY", "UID STORE", "UID EXPUNGE", "CREATE", "DELETE", "RENAME")
        return [
            line
            for line in self.commands()
            if line.startswith((*verbs, "SUBSCRIBE", "UNSUBSCRIBE"))
        ]

    # -- protocol --------------------------------------------------------------------------

    def _handle(self, command: Command) -> Sequence[Part]:
        key = f"UID {command.sub}" if command.verb == "UID" else command.verb
        for hook in self._hooks.pop(key, []):
            hook()
        if key in self._scripts:
            return self._scripts[key]
        queued = self._faults.get(key)
        kind, code = queued.pop(0) if queued else ("", None)
        if kind in ("no", "bad"):
            bracket = f" [{code}]" if code else ""
            return [f"{{tag}} {kind.upper()}{bracket} refused\r\n"]
        if kind == "drop_before":
            return [Close()]
        if kind == "stall":
            return [Stall()]
        if key == "LOGIN":
            return [_OK]
        if key == "LOGOUT":
            return ["* BYE bye\r\n", _OK, Close()]
        text = command.line.split(" ", 3 if command.verb == "UID" else 2)[-1]
        args = _args(text) if command.line.count(" ") > (2 if command.verb == "UID" else 1) else []
        if key == "CREATE" and (asked := _CREATE_USE.fullmatch(text)):
            args = [*_args(asked[1]), asked[2]]
        untagged, tagged = self._answer(key, args, command.conn)
        if kind == "drop_during":
            return [*untagged, Close()]
        if kind == "drop_after":
            return [*untagged, tagged, Close()]
        return [*untagged, tagged]

    def _answer(self, key: str, args: list[str], conn: int) -> tuple[list[Part], str]:
        match key:
            case "LIST":
                return self._list(special="RETURN" in args), _OK
            case "NAMESPACE":
                groups = [
                    "NIL"
                    if group is None
                    else "(" + "".join(f'({quoted(p)} "{d}")' for p, d in group) + ")"
                    for group in self.namespaces
                ]
                return [f"* NAMESPACE {' '.join(groups)}\r\n"], _OK
            case "STATUS":
                return self._status(_name(args[0]), args[1])
            case "SELECT" | "EXAMINE":
                return self._select(_name(args[0]), conn, examine=key == "EXAMINE")
            case "CREATE":
                return self._create(_name(args[0]), args[1:])
            case "DELETE":
                return self._delete(_name(args[0]))
            case "LSUB":
                return self._lsub(), _OK
            case "RENAME":
                return self._rename(_name(args[0]), _name(args[1]))
            case "SUBSCRIBE" | "UNSUBSCRIBE" if self.subscriptions == "refused":
                return [], "{tag} NO refused\r\n"
            case "SUBSCRIBE":
                self.subscribed.add(_name(args[0]))
                return [], _OK
            case "UNSUBSCRIBE":
                self.subscribed.discard(_name(args[0]))
                return [], _OK
        folder = self.folders.get(self._selected.get(conn, ""))
        if folder is None:
            return [], "{tag} BAD nothing selected\r\n"
        match key:
            case "UID SEARCH":
                found = (
                    _uid_set(args[args.index("UID") + 1], sorted(folder.messages))
                    if "UID" in args
                    else sorted(folder.messages)
                )
                return [f"* SEARCH {' '.join(map(str, found))}".rstrip() + "\r\n"], _OK
            case "UID FETCH":
                return self._fetch(folder, _uid_set(args[0], sorted(folder.messages))), _OK
            case "UID MOVE" | "UID COPY":
                return self._transfer(folder, args, move=key == "UID MOVE")
            case "UID STORE":
                for uid in _uid_set(args[0], sorted(folder.messages)):
                    folder.messages[uid].flags.add("\\Deleted")
                return [], _OK
            case "UID EXPUNGE":
                untagged: list[Part] = []
                for uid in _uid_set(args[0], sorted(folder.messages)):
                    if "\\Deleted" in folder.messages[uid].flags:
                        untagged.append(self._expunge(folder, uid))
                return untagged, _OK
        return [], "{tag} BAD unknown\r\n"

    def _list(self, *, special: bool) -> list[Part]:
        lines: list[Part] = []
        for folder in self.folders.values():
            flags = [*folder.attributes, *(folder.special if special else folder.plain)]
            sep = "NIL" if folder.delimiter is None else f'"{folder.delimiter}"'
            lines.append(f"* LIST ({' '.join(flags)}) {sep} {quoted(folder.name)}\r\n")
        return [*lines, *self.raw_list]

    def _status(self, name: str, items: str) -> tuple[list[Part], str]:
        folder = self.folders.get(name)
        if folder is None:
            return [], "{tag} NO [NONEXISTENT] no such folder\r\n"
        values = {
            "MESSAGES": len(folder.messages),
            "UIDNEXT": folder.uidnext,
            "UIDVALIDITY": folder.uidvalidity,
            "UNSEEN": 0,
        }
        got = " ".join(f"{item} {values[item]}" for item in items.strip("()").split())
        return [f"* STATUS {quoted(name)} ({got})\r\n"], _OK

    def _select(self, name: str, conn: int, *, examine: bool) -> tuple[list[Part], str]:
        folder = self.folders.get(name)
        if folder is None:
            self._selected.pop(conn, None)
            return [], "{tag} NO [NONEXISTENT] no such folder\r\n"
        self._selected[conn] = name
        access = "READ-ONLY" if examine or name in self.read_only else "READ-WRITE"
        return [
            f"* {len(folder.messages)} EXISTS\r\n",
            "* 0 RECENT\r\n",
            "* FLAGS (\\Seen \\Deleted)\r\n",
            f"* OK [UIDVALIDITY {folder.uidvalidity}] ok\r\n",
            f"* OK [UIDNEXT {folder.uidnext}] ok\r\n",
        ], f"{{tag}} OK [{access}] done\r\n"

    def _create(self, name: str, use: list[str]) -> tuple[list[Part], str]:
        if use and "CREATE-SPECIAL-USE" not in self.server.capabilities:
            return [], "{tag} BAD unknown\r\n"
        if name in self.folders:
            return [], "{tag} NO [ALREADYEXISTS] exists\r\n"
        parts = name.split(self.delimiter)
        for level in range(1, len(parts) + 1):
            prefix = self.delimiter.join(parts[:level])
            if prefix not in self.folders:
                self.add(prefix)
        if use and not self.ignore_use:
            self.folders[name].special = tuple(use)
        return [], _OK

    def _delete(self, name: str) -> tuple[list[Part], str]:
        if self.folders.pop(name, None) is None:
            return [], "{tag} NO [NONEXISTENT] no such folder\r\n"
        return [], _OK

    def _lsub(self) -> list[Part]:
        lines: list[Part] = []
        for name in sorted(self.subscribed):
            folder = self.folders.get(name)
            delimiter = folder.delimiter if folder else self.delimiter
            sep = "NIL" if delimiter is None else f'"{delimiter}"'
            lines.append(f"* LSUB () {sep} {quoted(name)}\r\n")
        return lines

    def _rename(self, old: str, new: str) -> tuple[list[Part], str]:
        inbox = old.upper() == "INBOX"
        old = "INBOX" if inbox else old
        if old not in self.folders:
            return [], "{tag} NO [NONEXISTENT] no such folder\r\n"
        if new in self.folders or new.upper() == "INBOX":
            return [], "{tag} NO [ALREADYEXISTS] exists\r\n"
        goal = self.rename_third_name or new
        if self.rename_creates_parents:
            parts = goal.split(self.delimiter)
            for level in range(1, len(parts)):
                parent = self.delimiter.join(parts[:level])
                if parent not in self.folders:
                    self.add(parent)
        below = () if inbox else (n for n in self.folders if n.startswith(old + self.delimiter))
        for name in [old, *sorted(below)]:
            if name in self.rename_leaves:
                continue
            renamed = goal + name[len(old) :]
            if inbox:
                source = self.folders[name]
                target = self.add(renamed)
                target.messages, source.messages = source.messages, {}
                target.uidnext = source.uidnext
            else:
                target = self.folders[renamed] = self.folders.pop(name)
                target.name = renamed
            if self.rename_unselectable:
                target.attributes = (*target.attributes, "\\Noselect")
            if self.subscriptions == "moved" and name in self.subscribed:
                self.subscribed.remove(name)
                self.subscribed.add(renamed)
        return [], "{tag} NO refused\r\n" if self.rename_says_no else _OK

    def _fetch(self, folder: Folder, uids: list[int]) -> list[Part]:
        lines: list[Part] = []
        order = sorted(folder.messages)
        for uid in uids:
            message = folder.messages[uid]
            subject = message.subject.encode("utf-8", "surrogateescape")
            local, _, domain = message.sender.partition("@")
            address = f"((NIL NIL {quoted(local)} {quoted(domain)}))"
            head = (
                f"* {order.index(uid) + 1} FETCH (UID {uid} "
                f"FLAGS ({' '.join(sorted(message.flags))}) "
                f'INTERNALDATE "17-Jul-2026 02:44:25 +0000" RFC822.SIZE {message.size} '
                f"ENVELOPE (NIL {{{len(subject)}}}\r\n"
            )
            tail = f" {address} NIL NIL NIL NIL NIL NIL NIL))\r\n"
            lines.append(head.encode() + subject + tail.encode())
        return lines

    def _expunge(self, folder: Folder, uid: int) -> Part:
        sequence = sorted(folder.messages).index(uid) + 1
        del folder.messages[uid]
        return f"* {sequence} EXPUNGE\r\n"

    def _transfer(self, source: Folder, args: list[str], *, move: bool) -> tuple[list[Part], str]:
        target = self.folders.get(_name(args[1]))
        if target is None:
            return [], "{tag} NO [TRYCREATE] no such folder\r\n"
        asked = _uid_set(args[0], sorted(source.messages))
        done = asked[: self.move_only] if move and self.move_only is not None else asked
        new = [
            self.deliver(target, Message(m.subject, m.sender, m.size, set(m.flags)))
            for m in (source.messages[uid] for uid in done)
        ]
        code = self._copyuid(target.uidvalidity, done, new)
        untagged: list[Part] = []
        if move:
            if code:
                untagged.append(f"* OK {code} moved\r\n")
            untagged += [self._expunge(source, uid) for uid in done]
            if len(done) < len(asked):
                return untagged, "{tag} NO [LIMIT] moved some\r\n"
            return untagged, _OK
        return untagged, f"{{tag}} OK {code} done\r\n" if code else _OK

    def _copyuid(self, validity: int, sources: list[int], targets: list[int]) -> str:
        if not sources:
            return ""
        kind = self.copyuid
        if callable(kind):
            return kind(validity, sources, targets)
        match kind:
            case "normal":
                sets = f"{_join(sources)} {_join(targets)}"
            case "absent":
                return ""
            case "short":
                if len(sources) == 1:
                    return ""
                sets = f"{_join(sources[:-1])} {_join(targets[:-1])}"
            case "malformed":
                sets = f"{_join(sources)} {_join(targets[:-1]) or '0'}"
            case "repeated":
                sets = f"{_join([sources[0], *sources])} {_join([targets[0], *targets])}"
            case "huge":
                sets = "1:4294967295 1:4294967295"
            case _:
                raise AssertionError(kind)
        return f"[COPYUID {validity} {sets}]"


class Clock:
    def __init__(self, start: float) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now


class Timer:
    def __init__(self, interval: float, function: Callable[[], None]) -> None:
        self.interval = interval
        self.function = function
        self.started = self.cancelled = False

    def start(self) -> None:
        self.started = True

    def cancel(self) -> None:
        self.cancelled = True

    def fire(self) -> None:
        self.function()


class Connector:
    """The real ``connect_write`` against the box. ``fail_connect``/``fail_login`` raise."""

    def __init__(self, w: SimpleNamespace, harness: Harness) -> None:
        self.w = w
        self.harness = harness
        self.logins = 0
        self.fail_connect: BaseException | None = None
        self.fail_login: BaseException | None = None

    def connect(self, scope: Any, handle: Any, *, deadline: float, started: float) -> Any:
        if self.fail_connect is not None:
            raise self.fail_connect
        box = self.harness.box
        return self.w.session.connect_write(
            HOST,
            box.server.port,
            TlsMode.IMPLICIT,
            scope=scope,
            deadline=deadline,
            started=started,
            limits=self.harness.limits,
            ca_file=box.tls.cert_file,
            handle=handle,
            clock=self.harness.clock,
            wall=self.harness.wall,
        )

    def log_in(self, session: Any) -> None:
        self.logins += 1
        if self.fail_login is not None:
            raise self.fail_login
        session.login(USER, "secret")


class Harness:
    """An engine on ``box`` with files under ``directory``; ``policy`` fields as keywords."""

    def __init__(
        self,
        w: SimpleNamespace,
        box: Box,
        directory: Path,
        *,
        operations: dict[str, Any] | None = None,
        limits: Limits | None = None,
        **policy: Any,
    ) -> None:
        self.w = w
        self.box = box
        self.directory = directory
        self.limits = limits or Limits()
        self.clock = Clock(1000.0)
        # Near the real time: the store's sweep compares it with file times.
        self.wall = Clock(int(time.time()) + 0.5)
        self.timers: list[Timer] = []
        self.store = ApprovalStore(directory / "approvals", clock=self.wall)
        self.audit = AuditLog(directory / "audit", clock=self.wall)
        ops = dict(w.engine.OPERATIONS if operations is None else operations)
        policy.setdefault("operations", frozenset(ops))
        self.policy = w.api.WritePolicy(ACCOUNT, limits=self.limits, **policy)
        self.connector = Connector(w, self)
        self.operations = ops
        self.engine = self.new_engine()

    def new_engine(self) -> Any:
        """A second one is what a server restart leaves."""
        return self.w.engine.Engine(
            {ACCOUNT: (self.policy, self.connector)},
            self.store,
            self.audit,
            operations=self.operations,
            clock=self.clock,
            wall=self.wall,
            timer_factory=self._timer,
        )

    def _timer(self, interval: float, function: Callable[[], None]) -> Timer:
        timer = Timer(interval, function)
        self.timers.append(timer)
        return timer

    def expire_deadline(self) -> None:
        """Fire the `L-13` timer of the commit in progress."""
        self.timers[-1].fire()

    def read(self, work: Callable[[Any], Any]) -> Any:
        session = connect(
            HOST,
            self.box.server.port,
            TlsMode.IMPLICIT,
            limits=self.limits,
            ca_file=self.box.tls.cert_file,
        )
        try:
            session.login(USER, "secret")
            session.refresh_capabilities()
            result = work(session)
            session.logout()
            return result
        finally:
            session.close()

    def propose(self, operation: str, request: Any = None, *, account: str = ACCOUNT) -> Any:
        return self.engine.propose(
            account,
            operation,
            request,
            read=self.read,
            deadline=Deadline.from_limits(self.limits),
        )

    def decide(self, proposal_id: str, decision: str = "approved") -> None:
        stored = self.store.read_proposal(proposal_id)
        assert stored is not None
        self.store.write_decision(
            DecisionRecord(
                proposal_id,
                "approved" if decision == "approved" else "declined",
                stored.sha256,
                datetime.fromtimestamp(int(self.wall()), UTC),
            )
        )

    def approved(self, operation: str, request: Any = None) -> str:
        proposal_id: str = self.propose(operation, request).proposal_id
        self.decide(proposal_id)
        return proposal_id

    def files(self) -> list[str]:
        directory = self.directory / "approvals"
        return sorted(p.name for p in directory.iterdir()) if directory.exists() else []

    def audit_lines(self) -> list[dict[str, Any]]:
        directory = self.directory / "audit"
        lines: list[dict[str, Any]] = []
        for kind in ("proposals", "commits"):
            for path in sorted(directory.glob(f"{kind}.*.jsonl")):
                lines += [json.loads(line) for line in path.read_text().splitlines()]
        return lines

    def events(self) -> list[str]:
        return [line["event"] for line in self.audit_lines()]
