"""``WriteSession`` against the fake server: wire, order, once, marks and failures
(A§6, A§2.5.5, T-28, T-32, T-33).
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from types import SimpleNamespace
from typing import Any

import pytest

from mailferret.imap import (
    CommandRejected,
    ConnectError,
    ConnectionDropped,
    DeadlineExceeded,
    ReadOnlySession,
    ReadOnlyViolation,
    ServerError,
    SessionTimeout,
    TlsMode,
)
from mailferret.imap.grammar import READ_POLICY
from mailferret.limits import Limits
from tests.support.imap_fake import Close, FakeImapServer, Stall, TlsMaterial
from tests.support.imap_verbs import UID_WRITE, WRITE_VERBS, write_lines
from tests.support.write_modules import write_modules
from tests.unit.imap.conftest import CAPS, HOST

OK = "{tag} OK done\r\n"
SELECT_OK = [
    b"* 2 EXISTS\r\n",
    b"* 0 RECENT\r\n",
    b"* FLAGS ()\r\n",
    b"* OK [UIDVALIDITY 3] ok\r\n",
    "{tag} OK [READ-WRITE] done\r\n",
]
COPIED = "{tag} OK [COPYUID 7 1,2 10,11] done\r\n"

Open = Callable[..., Any]


@pytest.fixture
def w() -> Iterator[SimpleNamespace]:
    with write_modules() as (grammar, session):
        yield SimpleNamespace(g=grammar, s=session)


@pytest.fixture
def server(tls_material: TlsMaterial) -> Iterator[FakeImapServer]:
    caps = [*CAPS, "MOVE"]
    with FakeImapServer(tls=tls_material, implicit_tls=True, capabilities=caps) as srv:
        srv.on("LOGIN", [OK])
        yield srv


class Clocks:
    def __init__(self) -> None:
        self.mono = 1000.0
        self.wall = 5000.0


@pytest.fixture
def clocks() -> Clocks:
    return Clocks()


@pytest.fixture
def opener(
    w: SimpleNamespace, server: FakeImapServer, tls_material: TlsMaterial, clocks: Clocks
) -> Iterator[Open]:
    opened: list[Any] = []

    def open_session(scope: Any, limits: Limits | None = None, select: Any = SELECT_OK) -> Any:
        server.on("SELECT", select, once=True)
        session = w.s.connect_write(
            HOST,
            server.port,
            TlsMode.IMPLICIT,
            scope=scope,
            deadline=clocks.mono + 90,
            started=clocks.wall,
            limits=limits or Limits(),
            ca_file=tls_material.cert_file,
            clock=lambda: clocks.mono,
            wall=lambda: clocks.wall,
        )
        opened.append(session)
        session.login("user@example.com", "secret")
        session.refresh_capabilities()  # as after any login; else imapclient asks mid-test
        return session

    yield open_session
    for session in opened:
        session.close()


def _move(w: SimpleNamespace, target: str = "Trash") -> Any:
    return w.g.WriteScope.move("INBOX", target, [1, 2], target_uidvalidity=7)


def _fallback(w: SimpleNamespace) -> Any:
    return w.g.WriteScope.copy_delete("INBOX", "Trash", [1, 2], target_uidvalidity=7)


def _ready(session: Any) -> Any:
    if session.scope.source is not None:
        assert session.select_source().writable
    session.begin_write()
    return session


def _wire(server: FakeImapServer) -> list[str]:
    return write_lines(server.commands)


def _verbs(server: FakeImapServer) -> list[str]:
    return [command.verb for command in server.commands]


def _refused(server: FakeImapServer, session: Any, call: Callable[[], Any], reason: str) -> None:
    """Refused before any byte, and the session is over."""
    before = list(server.wire)
    with pytest.raises(ReadOnlyViolation) as err:
        call()
    assert getattr(err.value, "write_reason", None) == reason
    assert err.value.__context__ is None
    assert not session.usable
    assert server.wire == before


def test_the_move_wire_equals_the_scope_and_ends_with_logout(
    w: SimpleNamespace, server: FakeImapServer, opener: Open
) -> None:
    server.on("UID MOVE", ["* OK [COPYUID 7 1:2 10:11] moved\r\n", b"* 1 EXPUNGE\r\n", OK])
    server.on("UID SEARCH", [b"* SEARCH\r\n", OK])
    session = _ready(opener(_move(w)))
    result = session.send(session.scope.steps[0])
    assert result == w.s.StepResult(True, None, {1: 10, 2: 11})
    session.search(["UID", "1,2"])
    session.logout()
    assert _wire(server) == ['SELECT "INBOX"', 'UID MOVE 1,2 "Trash"']
    assert _verbs(server)[-1] == "LOGOUT"
    assert not {"CLOSE", "EXPUNGE", "EXAMINE"} & set(_verbs(server))
    assert server.connections == 1


def test_the_fallback_wire_equals_the_scope(
    w: SimpleNamespace, server: FakeImapServer, opener: Open
) -> None:
    server.on("UID COPY", ["{tag} OK [COPYUID 7 1,1,2 10,10,11] done\r\n"])
    session = _ready(opener(_fallback(w)))
    for step in session.scope.steps:
        assert session.send(step).ok
    session.logout()
    assert _wire(server) == [
        'SELECT "INBOX"',
        'UID COPY 1,2 "Trash"',
        "UID STORE 1,2 +FLAGS.SILENT (\\Deleted)",
        "UID EXPUNGE 1,2",
    ]
    assert "CLOSE" not in _verbs(server)


def test_create_and_delete_wire(w: SimpleNamespace, server: FakeImapServer, opener: Open) -> None:
    server.on("SUBSCRIBE", ["{tag} NO [NOPERM] no\r\n"], once=True)
    session = _ready(opener(w.g.WriteScope.create(["a", "a/b"])))
    results = [session.send(step) for step in session.scope.steps]
    assert [(r.ok, r.server_code) for r in results] == [
        (True, None),
        (False, "NOPERM"),
        (True, None),
        (True, None),
    ]
    other = _ready(opener(w.g.WriteScope.delete("a/b")))
    for step in other.scope.steps:
        assert other.send(step).ok
    assert _wire(server) == [
        'CREATE "a"',
        'SUBSCRIBE "a"',
        'CREATE "a/b"',
        'SUBSCRIBE "a/b"',
        'DELETE "a/b"',
        'UNSUBSCRIBE "a/b"',
    ]


@pytest.mark.parametrize(
    ("use", "attribute"), [("archive", "Archive"), ("drafts", "Drafts"), ("sent", "Sent")]
)
def test_the_special_use_wire_form(
    w: SimpleNamespace, server: FakeImapServer, opener: Open, use: str, attribute: str
) -> None:
    name = 'p/a"b\\\u00e9'
    session = _ready(opener(w.g.WriteScope.create(["p", name], use)))
    assert all(session.send(step).ok for step in session.scope.steps)
    wire = '"p/a\\"b\\\\&AOk-"'
    assert _wire(server) == [
        'CREATE "p"',
        'SUBSCRIBE "p"',
        f"CREATE {wire} (USE (\\{attribute}))",
        f"SUBSCRIBE {wire}",
    ]
    assert not any(line.startswith("<literal") for line in server.wire)


@pytest.mark.parametrize("answer", ["NO [USEATTR]", "BAD"])
def test_a_refused_special_use_create_is_a_result(
    w: SimpleNamespace, server: FakeImapServer, opener: Open, answer: str
) -> None:
    server.on("CREATE", ["{tag} " + answer + " no\r\n"])
    session = _ready(opener(w.g.WriteScope.create(["a"], "sent")))
    result = session.send(session.scope.steps[0])
    assert (result.ok, result.server_code) == (False, "USEATTR" if "USEATTR" in answer else None)
    assert _wire(server) == ['CREATE "a" (USE (\\Sent))']


@pytest.mark.parametrize(
    ("scoped", "tried"),
    [(None, "sent"), ("sent", None), ("sent", "drafts"), ("sent", "trash")],
)
def test_a_create_with_another_use_is_not_sent(
    w: SimpleNamespace,
    server: FakeImapServer,
    opener: Open,
    scoped: str | None,
    tried: str | None,
) -> None:
    session = _ready(opener(w.g.WriteScope.create(["a"], scoped)))
    step = w.g.Step(w.g.WriteVerb.CREATE, "a", use=tried)
    if tried == "trash":
        before = list(server.wire)
        with pytest.raises(ServerError):
            session.send(step)
        assert server.wire == before
    else:
        _refused(server, session, lambda: session.send(step), "out_of_scope")


# The wire forms are written out: an imaplib that requotes a name fails on its minor.
@pytest.mark.parametrize(
    ("name", "wire"),
    [
        ('a"b', '"a\\"b"'),
        ("a\\b", '"a\\\\b"'),
        ("a&b", '"a&-b"'),
        ("Entw\u00fcrfe", '"Entw&APw-rfe"'),
        ("a\r\nEXPUNGE", '"a&AA0ACg-EXPUNGE"'),
        ("{5}", '"{5}"'),
        ("#a %*", '"#a %*"'),
        ("plain", '"plain"'),
    ],
)
def test_the_name_wire_form(
    w: SimpleNamespace, server: FakeImapServer, opener: Open, name: str, wire: str
) -> None:
    session = _ready(opener(w.g.WriteScope.create([name])))
    for step in session.scope.steps:
        assert session.send(step).ok
    assert _wire(server) == [f"CREATE {wire}", f"SUBSCRIBE {wire}"]
    assert not any(line.startswith("<literal") for line in server.wire)


def test_the_name_wire_form_of_select_and_move(
    w: SimpleNamespace, server: FakeImapServer, opener: Open
) -> None:
    scope = w.g.WriteScope.move('a"{1}', "b\\\u00e9", [1], target_uidvalidity=7)
    session = _ready(opener(scope))
    assert session.send(scope.steps[0]).ok
    assert _wire(server) == ['SELECT "a\\"{1}"', 'UID MOVE 1 "b\\\\&AOk-"']


@pytest.mark.parametrize(
    "change",
    [{"name": "Other"}, {"uids": (1,)}, {"uids": (1, 2, 3)}, {"uids": (2, 1)}],
)
def test_a_command_that_differs_from_the_scope_is_not_sent(
    w: SimpleNamespace, server: FakeImapServer, opener: Open, change: dict[str, Any]
) -> None:
    session = _ready(opener(_move(w)))
    fields = {"verb": w.g.WriteVerb.MOVE, "name": "Trash", "uids": (1, 2), **change}
    _refused(server, session, lambda: session.send(w.g.Step(**fields)), "out_of_scope")


@pytest.mark.parametrize("verb", ["COPY", "STORE_DELETED", "EXPUNGE", "CREATE", "DELETE"])
def test_another_verb_is_not_sent(
    w: SimpleNamespace, server: FakeImapServer, opener: Open, verb: str
) -> None:
    session = _ready(opener(_move(w)))
    named = verb in ("COPY", "CREATE", "DELETE")
    uids = () if verb in ("CREATE", "DELETE") else (1, 2)
    step = w.g.Step(w.g.WriteVerb[verb], "Trash" if named else None, uids)
    _refused(server, session, lambda: session.send(step), "out_of_scope")


@pytest.mark.parametrize("index", [1, 2])
def test_a_step_out_of_order_is_not_sent(
    w: SimpleNamespace, server: FakeImapServer, opener: Open, index: int
) -> None:
    session = _ready(opener(_fallback(w)))
    step = session.scope.steps[index]
    _refused(server, session, lambda: session.send(step), "out_of_scope")


def test_a_step_is_sent_once(w: SimpleNamespace, server: FakeImapServer, opener: Open) -> None:
    session = _ready(opener(_move(w)))
    session.send(session.scope.steps[0])
    _refused(server, session, lambda: session.send(session.scope.steps[0]), "out_of_scope")


def test_a_refused_step_is_not_sent_again(
    w: SimpleNamespace, server: FakeImapServer, opener: Open
) -> None:
    server.on("UID MOVE", ["{tag} NO [OVERQUOTA] no\r\n"])
    session = _ready(opener(_move(w)))
    assert session.send(session.scope.steps[0]) == w.s.StepResult(False, "OVERQUOTA")
    assert session.usable
    _refused(server, session, lambda: session.send(session.scope.steps[0]), "out_of_scope")


def test_a_move_answered_no_keeps_the_copyuid_of_what_moved(
    w: SimpleNamespace, server: FakeImapServer, opener: Open
) -> None:
    server.on("UID MOVE", ["* OK [COPYUID 7 1 10] part\r\n", "{tag} NO failed\r\n"])
    session = _ready(opener(_move(w)))
    assert session.send(session.scope.steps[0]) == w.s.StepResult(False, None, {1: 10})


@pytest.mark.parametrize("answer", ["NO", "BAD"])
@pytest.mark.parametrize("failing", [0, 1, 2])
def test_nothing_depending_on_a_refused_step_is_sent(
    w: SimpleNamespace, server: FakeImapServer, opener: Open, failing: int, answer: str
) -> None:
    for i, key in enumerate(["UID COPY", "UID STORE", "UID EXPUNGE"]):
        reply = COPIED if i == 0 else OK
        server.on(key, [f"{{tag}} {answer} no\r\n" if i == failing else reply])
    session = _ready(opener(_fallback(w)))
    results = [session.send(step) for step in session.scope.steps[: failing + 1]]
    assert [r.ok for r in results] == [True] * failing + [False]
    if failing < 2:
        step = session.scope.steps[failing + 1]
        _refused(server, session, lambda: session.send(step), "dependency_unmet")


def test_a_failed_create_stops_its_subscribe(
    w: SimpleNamespace, server: FakeImapServer, opener: Open
) -> None:
    server.on("CREATE", ["{tag} NO [ALREADYEXISTS] no\r\n"])
    session = _ready(opener(w.g.WriteScope.create(["a"])))
    assert session.send(session.scope.steps[0]).server_code == "ALREADYEXISTS"
    step = session.scope.steps[1]
    _refused(server, session, lambda: session.send(step), "dependency_unmet")


def test_a_failed_delete_stops_its_unsubscribe(
    w: SimpleNamespace, server: FakeImapServer, opener: Open
) -> None:
    server.on("DELETE", ["{tag} NO no\r\n"])
    session = _ready(opener(w.g.WriteScope.delete("a")))
    assert not session.send(session.scope.steps[0]).ok
    step = session.scope.steps[1]
    _refused(server, session, lambda: session.send(step), "dependency_unmet")


@pytest.mark.parametrize(
    "reply",
    [
        [OK],
        ["{tag} OK [COPYUID 7 1 10] done\r\n"],
        ["{tag} OK [COPYUID 8 1,2 10,11] done\r\n"],
        ["{tag} OK [COPYUID 7 1,2 10] done\r\n"],
        ["{tag} OK [COPYUID 7 2:1 10:11] done\r\n"],
        ["{tag} OK [COPYUID 7 1:4294967295 1:4294967295] done\r\n"],
        ["{tag} OK [COPYUID 7 1,3 10,11] done\r\n"],
        ["{tag} OK [COPYUID 7 1,2 10,10] done\r\n"],
        ["{tag} OK [COPYUID 7 1,2 10,11 ] done\r\n"],
        ["{tag} OK  [COPYUID 7 1,2 10,11] done\r\n"],
        ["{tag} OK done [COPYUID 7 1,2 10,11]\r\n"],
        ["* OK [COPYUID 7 1,2 20,21] x\r\n", COPIED],
        ["* OK [COPYUID bad] x\r\n", COPIED],
        ["* NO [COPYUID 7 1,2 10,11] x\r\n", OK],
    ],
)
def test_no_store_without_a_full_copyuid(
    w: SimpleNamespace, server: FakeImapServer, opener: Open, reply: list[str]
) -> None:
    server.on("UID COPY", reply)
    session = _ready(opener(_fallback(w)))
    assert session.send(session.scope.steps[0]).ok
    step = session.scope.steps[1]
    _refused(server, session, lambda: session.send(step), "dependency_unmet")


@pytest.mark.parametrize(
    "reply",
    [
        ["* OK [COPYUID 7 1,2 10,11] x\r\n", OK],
        ["* OK [COPYUID 7 1,2 10,11] x\r\n", COPIED],
        ["* OK [copyuid 7 1:2 10:11]\r\n", OK],
    ],
)
def test_a_copyuid_is_read_from_either_line(
    w: SimpleNamespace, server: FakeImapServer, opener: Open, reply: list[str]
) -> None:
    server.on("UID COPY", reply)
    session = _ready(opener(_fallback(w)))
    assert session.send(session.scope.steps[0]).copied == {1: 10, 2: 11}
    assert session.send(session.scope.steps[1]).ok


@pytest.mark.parametrize("key", ["UID COPY", "UID STORE", "UID EXPUNGE"])
def test_a_drop_is_raised_and_nothing_is_reopened(
    w: SimpleNamespace, server: FakeImapServer, opener: Open, key: str
) -> None:
    server.on(key, [Close()])
    server.on("UID COPY", [COPIED])
    session = _ready(opener(_fallback(w)))
    with pytest.raises(ConnectionDropped):
        for step in session.scope.steps:
            session.send(step)
    assert not session.usable
    assert session.wrote
    assert server.connections == 1
    assert sum(line.startswith(key) for line in _wire(server)) == 1


def test_a_read_timeout_is_raised(w: SimpleNamespace, server: FakeImapServer, opener: Open) -> None:
    server.on("UID MOVE", [Stall()])
    session = _ready(opener(_move(w), Limits(imap_read_seconds=1)))
    with pytest.raises(SessionTimeout):
        session.send(session.scope.steps[0])
    assert not session.usable and session.wrote


def test_a_bye_without_a_completion_is_not_success(
    w: SimpleNamespace, server: FakeImapServer, opener: Open
) -> None:
    server.on("UID MOVE", [b"* BYE gone\r\n", Close()])
    session = _ready(opener(_move(w)))
    with pytest.raises((ConnectionDropped, ServerError)):
        session.send(session.scope.steps[0])
    assert not session.usable


@pytest.mark.parametrize("hook", ["_command_complete", "readline"])
def test_a_close_from_another_thread_after_the_line_left_is_no_violation(
    w: SimpleNamespace, server: FakeImapServer, opener: Open, hook: str
) -> None:
    arrived = threading.Event()
    closed: list[bool] = []

    def receive(_: Any) -> list[Any]:
        arrived.set()
        return [Stall()]

    server.on("UID MOVE", receive)
    session = _ready(opener(_move(w)))
    original = getattr(session._imap, hook)

    def close_first(*args: Any) -> Any:
        if not closed and session._imap._progress.next_step:
            assert arrived.wait(10)
            other = threading.Thread(target=session.close)
            other.start()
            other.join()
            closed.append(True)
        return original(*args)

    setattr(session._imap, hook, close_first)
    with pytest.raises(ConnectionDropped):
        session.send(session.scope.steps[0])
    assert closed
    assert session.wrote and not session.usable
    assert _wire(server) == ['SELECT "INBOX"', 'UID MOVE 1,2 "Trash"']


@pytest.mark.parametrize("loss", ["closed", "dropped"])
def test_begin_write_on_a_lost_session_sets_no_mark(
    w: SimpleNamespace, server: FakeImapServer, opener: Open, loss: str
) -> None:
    server.on("NOOP", [Close()])
    session = opener(_move(w))
    session.select_source()
    if loss == "closed":
        session.close()
    else:
        with pytest.raises(ConnectionDropped):
            session.noop()
    with pytest.raises(ReadOnlyViolation):
        session.begin_write()
    assert not session.wrote


def test_the_trailer_of_a_literal_is_not_read_as_a_response(
    w: SimpleNamespace, server: FakeImapServer, opener: Open
) -> None:
    trailer = [b"* 1 FETCH (X {1}\r\n", b"a", b"* OK [COPYUID 7 1,2 20,21] )\r\n"]
    server.on("UID COPY", [*trailer, COPIED])
    session = _ready(opener(_fallback(w)))
    assert session.send(session.scope.steps[0]).copied == {1: 10, 2: 11}


def test_no_write_before_begin_write(
    w: SimpleNamespace, server: FakeImapServer, opener: Open
) -> None:
    session = opener(_move(w))
    session.select_source()
    assert not session.wrote
    _refused(server, session, lambda: session.send(session.scope.steps[0]), "not_begun")


def test_no_uid_write_before_the_select(
    w: SimpleNamespace, server: FakeImapServer, opener: Open
) -> None:
    session = opener(_move(w))
    session.begin_write()
    # imaplib itself refuses a UID command with nothing selected; take that away.
    session._imap.state = "SELECTED"
    _refused(server, session, lambda: session.send(session.scope.steps[0]), "source_not_writable")


def test_a_failed_select(w: SimpleNamespace, server: FakeImapServer, opener: Open) -> None:
    session = opener(_move(w), select=["{tag} NO [NONEXISTENT] no\r\n"])
    with pytest.raises(CommandRejected):
        session.select_source()
    session.begin_write()
    session._imap.state = "SELECTED"
    _refused(server, session, lambda: session.send(session.scope.steps[0]), "source_not_writable")


@pytest.mark.parametrize(
    "reply",
    [
        ["{tag} OK [READ-ONLY] done\r\n"],
        [b"* OK [READ-ONLY] x\r\n", "{tag} OK done\r\n"],
    ],
)
def test_a_read_only_select(
    w: SimpleNamespace, server: FakeImapServer, opener: Open, reply: list[Any]
) -> None:
    session = opener(_move(w), select=reply)
    assert session.select_source() == w.s.Selected(None, False)
    assert session.usable
    session.logout()
    assert _verbs(server)[-1] == "LOGOUT"
    other = opener(_move(w), select=reply)
    other.select_source()
    other.begin_write()
    _refused(server, other, lambda: other.send(other.scope.steps[0]), "source_not_writable")


def test_select_returns_the_uidvalidity(w: SimpleNamespace, opener: Open) -> None:
    assert opener(_move(w)).select_source() == w.s.Selected(3, True)


def test_one_select_of_the_source_only(
    w: SimpleNamespace, server: FakeImapServer, opener: Open
) -> None:
    session = opener(_move(w))
    session.select_source()
    _refused(server, session, session.select_source, "out_of_scope")
    other = opener(_move(w))

    def select_other() -> None:
        other._run(None, lambda c: c.select_folder("Other"))

    _refused(server, other, select_other, "out_of_scope")
    create = opener(w.g.WriteScope.create(["a"]))
    _refused(server, create, create.select_source, "out_of_scope")


def test_examine_is_not_sent(w: SimpleNamespace, server: FakeImapServer, opener: Open) -> None:
    session = opener(_move(w))
    _refused(server, session, lambda: session.examine("INBOX"), "out_of_scope")


@pytest.mark.parametrize(
    ("command", "args"),
    [("expunge", ()), ("close_folder", ()), ("rename_folder", ("a", "b"))],
)
def test_what_a_scope_cannot_express_is_not_sent(
    w: SimpleNamespace,
    server: FakeImapServer,
    opener: Open,
    command: str,
    args: tuple[str, ...],
) -> None:
    session = _ready(opener(_move(w)))
    before = list(server.wire)
    with pytest.raises(ReadOnlyViolation):
        session._run(None, lambda c: getattr(c, command)(*args))
    assert server.wire == before
    assert not session.usable


@pytest.mark.parametrize(
    ("mono", "wall", "ok"),
    [(0, 0, True), (0, -2.5, True), (84, 0, True), (85, 0, False), (0, 89, True), (0, 90, False)],
)
def test_begin_write_at_the_deadline(
    w: SimpleNamespace,
    server: FakeImapServer,
    opener: Open,
    clocks: Clocks,
    mono: float,
    wall: float,
    ok: bool,
) -> None:
    session = opener(_move(w))
    session.select_source()
    clocks.mono += mono
    clocks.wall += wall
    if ok:
        session.begin_write()
        assert session.wrote
        return
    with pytest.raises(DeadlineExceeded):
        session.begin_write()
    assert not session.wrote
    _refused(server, session, lambda: session.send(session.scope.steps[0]), "not_begun")


def test_an_expired_session_neither_begins_nor_sends(
    w: SimpleNamespace, server: FakeImapServer, opener: Open
) -> None:
    session = opener(_move(w))
    session.select_source()
    session.expire()
    before = list(server.wire)
    with pytest.raises(DeadlineExceeded):
        session.begin_write()
    with pytest.raises(DeadlineExceeded):
        session.send(session.scope.steps[0])
    assert not session.wrote
    assert server.wire == before


def test_expiry_during_a_write_keeps_the_mark(
    w: SimpleNamespace, server: FakeImapServer, opener: Open
) -> None:
    session: Any

    def expire(_: Any) -> list[Any]:
        session.expire()
        return [Stall()]

    server.on("UID MOVE", expire)
    session = _ready(opener(_move(w)))
    with pytest.raises(DeadlineExceeded):
        session.send(session.scope.steps[0])
    assert session.wrote


def test_the_two_sessions_and_policies_are_apart(w: SimpleNamespace) -> None:
    assert not issubclass(w.s.WriteSession, ReadOnlySession)
    assert not issubclass(ReadOnlySession, w.s.WriteSession)
    for cls in (w.s.GuardedWritePlain, w.s.GuardedWriteTLS):
        assert cls.policy is w.g.WRITE_POLICY
    assert w.g.WRITE_POLICY is not READ_POLICY


@pytest.mark.parametrize("owner", ["GuardedWriteTLS", "GuardedWritePlain"])
def test_a_replaced_write_policy_refuses_before_any_socket(
    w: SimpleNamespace,
    server: FakeImapServer,
    opener: Open,
    monkeypatch: pytest.MonkeyPatch,
    owner: str,
) -> None:
    monkeypatch.setattr(getattr(w.s, owner), "policy", READ_POLICY, raising=False)
    with pytest.raises(ConnectError) as err:
        opener(_move(w))
    assert err.value.code == "hook_unavailable"
    assert server.connections == 0


def test_the_scope_is_bound_once_and_required(
    w: SimpleNamespace, server: FakeImapServer, opener: Open, tls_material: TlsMaterial
) -> None:
    session = opener(_move(w))
    with pytest.raises(ReadOnlyViolation):
        session._imap.bind(_move(w, "Other"))
    with pytest.raises(TypeError):
        w.s.connect_write(
            HOST,
            server.port,
            TlsMode.IMPLICIT,
            scope=None,
            deadline=0,
            started=0,
            limits=Limits(),
            ca_file=tls_material.cert_file,
        )
    unbound = w.s._connect(
        HOST,
        server.port,
        TlsMode.IMPLICIT,
        limits=Limits(),
        ca_file=tls_material.cert_file,
        handle=None,
        client_cls=w.s._WriteClient,
        session_cls=w.s.WriteSession,
        policy=w.g.WRITE_POLICY,
    )
    unbound.login("user@example.com", "secret")

    def create() -> None:
        unbound._run(None, lambda c: c.create_folder("a"))

    _refused(server, unbound, create, "out_of_scope")


def test_the_shared_verb_lists_name_every_write_verb(w: SimpleNamespace) -> None:
    words = [verb.value.split(" ") for verb in w.g.WriteVerb]
    assert {x[0] for x in words if x[0] != "UID"} == WRITE_VERBS
    assert {x[1] for x in words if x[0] == "UID"} == UID_WRITE


def test_starttls_uses_the_write_guard_too(w: SimpleNamespace, tls_material: TlsMaterial) -> None:
    with FakeImapServer(tls=tls_material, capabilities=CAPS) as srv:
        session = w.s.connect_write(
            HOST,
            srv.port,
            TlsMode.STARTTLS,
            scope=w.g.WriteScope.delete("a"),
            deadline=0,
            started=0,
            limits=Limits(),
            ca_file=tls_material.cert_file,
        )
        try:
            assert type(session._imap) is w.s.GuardedWritePlain
        finally:
            session.close()


def _rename(w: SimpleNamespace) -> Any:
    return w.g.WriteScope.rename("a", "b", ["a", "a/c", "a/d"])


def test_the_rename_wire_equals_the_scope(
    w: SimpleNamespace, server: FakeImapServer, opener: Open
) -> None:
    session = _ready(opener(_rename(w)))
    assert all(session.send(step).ok for step in session.scope.steps)
    session.logout()
    assert _wire(server) == [
        'RENAME "a" "b"',
        'SUBSCRIBE "b"',
        'SUBSCRIBE "b/c"',
        'SUBSCRIBE "b/d"',
        'UNSUBSCRIBE "a"',
        'UNSUBSCRIBE "a/c"',
        'UNSUBSCRIBE "a/d"',
    ]
    assert "SELECT" not in _verbs(server)


# Written out, as for test_the_name_wire_form.
@pytest.mark.parametrize(
    ("old", "new", "old_wire", "new_wire"),
    [
        ('a"b', "a\\b", '"a\\"b"', '"a\\\\b"'),
        ("a&b", "Entw\u00fcrfe", '"a&-b"', '"Entw&APw-rfe"'),
        ("a\r\nEXPUNGE", "{5}", '"a&AA0ACg-EXPUNGE"', '"{5}"'),
        ("#a %*", "plain", '"#a %*"', '"plain"'),
    ],
)
def test_the_rename_wire_form(
    w: SimpleNamespace,
    server: FakeImapServer,
    opener: Open,
    old: str,
    new: str,
    old_wire: str,
    new_wire: str,
) -> None:
    session = _ready(opener(w.g.WriteScope.rename(old, new)))
    assert session.send(session.scope.steps[0]).ok
    assert _wire(server) == [f"RENAME {old_wire} {new_wire}"]
    assert not any(line.startswith("<literal") for line in server.wire)


@pytest.mark.parametrize(
    ("name", "new_name"),
    [("x", "b"), ("a", "x"), ("b", "a")],
    ids=["wrong old", "wrong new", "swapped"],
)
def test_a_rename_step_that_differs_is_not_sent(
    w: SimpleNamespace, server: FakeImapServer, opener: Open, name: str, new_name: str
) -> None:
    session = _ready(opener(_rename(w)))
    step = w.g.Step(w.g.WriteVerb.RENAME, name, new_name=new_name)
    _refused(server, session, lambda: session.send(step), "out_of_scope")


def test_a_subscription_is_not_the_first_step(
    w: SimpleNamespace, server: FakeImapServer, opener: Open
) -> None:
    session = _ready(opener(_rename(w)))
    step = session.scope.steps[1]
    _refused(server, session, lambda: session.send(step), "out_of_scope")
    assert "SUBSCRIBE" not in _verbs(server)


def test_a_subscription_waits_for_the_answer_to_the_rename(
    w: SimpleNamespace, server: FakeImapServer, opener: Open
) -> None:
    session: Any
    reasons: list[str] = []

    def unanswered(_: Any) -> list[Any]:
        # The send gate stops a second line here, so the scope's dependency is asked directly.
        command = w.g.parse_write(b'A1 SUBSCRIBE "b"\r\n', b"A1")
        try:
            w.s.WriteGuardMixin._admit(session._imap._progress, command)
        except w.g.WriteRefused as refused:
            reasons.append(refused.write_reason)
        return [OK]

    server.on("RENAME", unanswered)
    session = _ready(opener(_rename(w)))
    assert session.send(session.scope.steps[0]).ok
    assert reasons == ["dependency_unmet"]
    assert _wire(server) == ['RENAME "a" "b"']
    assert session.send(session.scope.steps[1]).ok


@pytest.mark.parametrize("answer", ["NO", "BAD"])
def test_no_subscription_after_a_refused_rename(
    w: SimpleNamespace, server: FakeImapServer, opener: Open, answer: str
) -> None:
    server.on("RENAME", ["{tag} " + answer + " no\r\n"])
    session = _ready(opener(_rename(w)))
    assert not session.send(session.scope.steps[0]).ok
    step = session.scope.steps[1]
    _refused(server, session, lambda: session.send(step), "dependency_unmet")
    assert "SUBSCRIBE" not in _verbs(server)


def test_a_refused_subscription_step_does_not_block_the_rest(
    w: SimpleNamespace, server: FakeImapServer, opener: Open
) -> None:
    for verb in ("SUBSCRIBE", "UNSUBSCRIBE"):
        server.on(verb, [OK], once=True)
        server.on(verb, ["{tag} NO no\r\n"], once=True)
    session = _ready(opener(_rename(w)))
    results = [session.send(step).ok for step in session.scope.steps]
    assert results == [True, True, False, True, True, False, True]
    assert len(_wire(server)) == len(session.scope.steps)


def test_a_write_session_reads_the_subscriptions_without_using_a_step(
    w: SimpleNamespace, server: FakeImapServer, opener: Open
) -> None:
    server.on("LSUB", [b'* LSUB () "/" "a"\r\n', OK])
    session = opener(_rename(w))
    assert [name for _, _, name in session.list_subscribed()] == ["a"]
    assert _ready(session).send(session.scope.steps[0]).ok
