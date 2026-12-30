"""The write grammar, scope and response codes (A§6, A§2.5.6, T-28, T-33).

The write modules are loaded per test only: see ``tests.support.write_modules``.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st

from mailferret.imap import ReadOnlyViolation
from tests.support.write_modules import write_modules
from tests.unit.imap.support import Sink, make_sink

TAG = b"A1"


@pytest.fixture
def w() -> Iterator[SimpleNamespace]:
    with write_modules() as (grammar, session):
        yield SimpleNamespace(g=grammar, s=session)


@pytest.mark.parametrize(
    ("rest", "verb", "name", "uids"),
    [
        (b'SELECT "INBOX"', None, b"INBOX", ()),
        (b"SELECT INBOX", None, b"INBOX", ()),
        (b'CREATE "a b"', "CREATE", b"a b", ()),
        (b'DELETE "a\\"b\\\\c"', "DELETE", b'a"b\\c', ()),
        (b'SUBSCRIBE "{5}"', "SUBSCRIBE", b"{5}", ()),
        (b"UNSUBSCRIBE x", "UNSUBSCRIBE", b"x", ()),
        (b'UID MOVE 1,2 "Trash"', "MOVE", b"Trash", (1, 2)),
        (b"UID COPY 4294967295 Trash", "COPY", b"Trash", (4294967295,)),
        (b"UID STORE 3 +FLAGS.SILENT (\\Deleted)", "STORE_DELETED", None, (3,)),
        (b"UID EXPUNGE 3,4", "EXPUNGE", None, (3, 4)),
    ],
)
def test_accepted_lines(
    w: SimpleNamespace, rest: bytes, verb: str | None, name: bytes | None, uids: tuple[int, ...]
) -> None:
    line = w.g.parse_write(TAG + b" " + rest + b"\r\n", TAG)
    assert line == w.g.WriteLine(None if verb is None else w.g.WriteVerb[verb], name, uids)


@pytest.mark.parametrize(
    ("attribute", "use"), [(b"Archive", "archive"), (b"Drafts", "drafts"), (b"Sent", "sent")]
)
def test_accepted_special_use_lines(w: SimpleNamespace, attribute: bytes, use: str) -> None:
    rest = b'CREATE "a b" (USE (\\' + attribute + b"))"
    line = w.g.parse_write(TAG + b" " + rest + b"\r\n", TAG)
    assert line == w.g.WriteLine(w.g.WriteVerb.CREATE, b"a b", use=use)


DENIED = [
    b"CREATE x (USE (\\Trash))",
    b"CREATE x (USE (\\Junk))",
    b"CREATE x (USE (\\All))",
    b"CREATE x (USE (\\Flagged))",
    b"CREATE x (USE (\\Important))",
    b"CREATE x (USE (\\Sent \\Drafts))",
    b"CREATE x (USE (\\Sent) (\\Drafts))",
    b"CREATE x (USE ())",
    b"CREATE x (USE (\\sent))",
    b"CREATE x (use (\\Sent))",
    b"create x (USE (\\Sent))",
    b"CREATE x  (USE (\\Sent))",
    b"CREATE x (USE  (\\Sent))",
    b"CREATE x (USE ( \\Sent))",
    b"CREATE x (USE (\\Sent)) ",
    b"CREATE x (USE (Sent))",
    b"CREATE x(USE (\\Sent))",
    b"CREATE (USE (\\Sent))",
    b"DELETE x (USE (\\Sent))",
    b"SELECT x (USE (\\Sent))",
    b"SUBSCRIBE x (USE (\\Sent))",
    b"EXAMINE INBOX",
    b"examine INBOX",
    b"EXPUNGE",
    b"CLOSE",
    b"UNSELECT",
    b"STORE 1 +FLAGS.SILENT (\\Deleted)",
    b"COPY 1 x",
    b"MOVE 1 x",
    b"APPEND x {1}",
    b"RENAME a b",
    b"SETACL a b c",
    b"ENABLE UTF8=ACCEPT",
    b"IDLE",
    b"UID",
    b"UID CLOSE",
    b"UID EXPUNGE",
    b"UID EXPUNGE 1:2",
    b"UID EXPUNGE 1:*",
    b"UID EXPUNGE *",
    b"UID EXPUNGE 0",
    b"UID EXPUNGE 01",
    b"UID EXPUNGE 4294967296",
    b"UID EXPUNGE 1,1",
    b"UID EXPUNGE 1,",
    b"UID EXPUNGE 1 ",
    b"UID EXPUNGE " + b",".join(b"%d" % uid for uid in range(1, 102)),
    b"UID MOVE 1:3 x",
    b"UID MOVE * x",
    b"UID MOVE 1  x",
    b"UID MOVE 1 x y",
    b"UID MOVE 1",
    b"UID MOVE 1 {1}",
    b"UID MOVE 1 {1+}",
    b"UID MOVE 1 x*",
    b"UID MOVE 1 %",
    b"UID MOVE 1 (x)",
    b'UID MOVE 1 "x',
    b'UID MOVE 1 "x\\y"',
    b'UID MOVE 1 ""x',
    b"UID COPY 1 x (CHANGEDSINCE 1)",
    b"uid copy 1 x",
    b"UID STORE 1 +FLAGS (\\Deleted)",
    b"UID STORE 1 -FLAGS.SILENT (\\Deleted)",
    b"UID STORE 1 FLAGS.SILENT (\\Deleted)",
    b"UID STORE 1 +FLAGS.SILENT (\\Seen)",
    b"UID STORE 1 +FLAGS.SILENT (\\Deleted \\Seen)",
    b"UID STORE 1 +FLAGS.SILENT \\Deleted",
    b"SELECT INBOX (CONDSTORE)",
    b"SELECT {5}",
    b"CREATE",
    b"CREATE a b",
    b"DELETE {1}",
    b"SUBSCRIBE",
]


@pytest.mark.parametrize("rest", DENIED)
def test_denied_lines(w: SimpleNamespace, rest: bytes) -> None:
    with pytest.raises(ReadOnlyViolation):
        w.g.WRITE_POLICY.parse_armed(TAG + b" " + rest + b"\r\n", TAG)


@pytest.mark.parametrize(
    "data",
    [
        b'A1 CREATE "x"',
        b'A1 CREATE "x\r\ny"\r\n',
        b"A1 CREATE x\r\nA2 EXPUNGE\r\n",
        b"A1 CREATE x\n",
        b'A1 CREATE "\x00"\r\n',
        b'A1 CREATE "\xc3\xa9"\r\n',
        b"A2 CREATE x\r\n",
        b"A1CREATE x\r\n",
    ],
)
def test_denied_line_shapes(w: SimpleNamespace, data: bytes) -> None:
    with pytest.raises(ReadOnlyViolation):
        w.g.WRITE_POLICY.parse_armed(data, TAG)


def test_read_lines_are_left_to_the_read_grammar(w: SimpleNamespace) -> None:
    for rest in (b"UID SEARCH UID 1", b'STATUS "x" (MESSAGES)', b"LOGOUT"):
        assert w.g.parse_write(TAG + b" " + rest + b"\r\n", TAG) is None
    assert w.g.WRITE_POLICY.parse_armed(b"A1 LOGOUT\r\n", TAG).verb == "LOGOUT"


def test_the_early_name_check(w: SimpleNamespace) -> None:
    policy = w.g.WRITE_POLICY
    for name, arg in [("UID", "MOVE"), ("UID", "STORE"), ("UID", "SEARCH"), ("SELECT", None)]:
        policy.vet_name(name, arg)
    for name, arg in [("EXAMINE", None), ("EXPUNGE", None), ("CLOSE", None), ("UID", "APPEND")]:
        with pytest.raises(ReadOnlyViolation):
            policy.vet_name(name, arg)


def test_the_four_shapes(w: SimpleNamespace) -> None:
    verb = w.g.WriteVerb
    scope = w.g.WriteScope
    move = scope.move("INBOX", "Trash", [2, 1], target_uidvalidity=7)
    assert [(s.verb, s.name, s.uids, s.after) for s in move.steps] == [
        (verb.MOVE, "Trash", (1, 2), None)
    ]
    copy = scope.copy_delete("INBOX", "Trash", [1], target_uidvalidity=7)
    assert [(s.verb, s.name, s.after) for s in copy.steps] == [
        (verb.COPY, "Trash", None),
        (verb.STORE_DELETED, None, 0),
        (verb.EXPUNGE, None, 1),
    ]
    create = scope.create(["a", "a/b", "a/b/c"])
    assert [(s.verb, s.name, s.after) for s in create.steps] == [
        (verb.CREATE, "a", None),
        (verb.SUBSCRIBE, "a", 0),
        (verb.CREATE, "a/b", 0),
        (verb.SUBSCRIBE, "a/b", 2),
        (verb.CREATE, "a/b/c", 2),
        (verb.SUBSCRIBE, "a/b/c", 4),
    ]
    assert [(s.verb, s.after) for s in scope.delete("a").steps] == [
        (verb.DELETE, None),
        (verb.UNSUBSCRIBE, 0),
    ]


@pytest.mark.parametrize(
    "build",
    [
        lambda g: g.WriteScope.move("a", "a", [1], target_uidvalidity=1),
        lambda g: g.WriteScope.move("a", "b", [], target_uidvalidity=1),
        lambda g: g.WriteScope.move("a", "b", [1, 1], target_uidvalidity=1),
        lambda g: g.WriteScope.move("a", "b", [0], target_uidvalidity=1),
        lambda g: g.WriteScope.move("a", "b", [True], target_uidvalidity=1),
        lambda g: g.WriteScope.move("a", "b", range(1, 102), target_uidvalidity=1),
        lambda g: g.WriteScope.move("a", "b", [1], target_uidvalidity=0),
        lambda g: g.WriteScope.move("a", "b", [1], target_uidvalidity=None),
        lambda g: g.WriteScope.copy_delete("", "b", [1], target_uidvalidity=1),
        lambda g: g.WriteScope.move("Inbox", "INBOX", [1], target_uidvalidity=1),
        lambda g: g.WriteScope.copy_delete("INBOX", "inbox", [1], target_uidvalidity=1),
        lambda g: g.WriteScope.create([]),
        lambda g: g.WriteScope.create(["a", "b"]),
        lambda g: g.WriteScope.create(["a", "a"]),
        lambda g: g.WriteScope.create(["a" * n for n in range(1, 12)]),
        lambda g: g.WriteScope.create(["a"], "trash"),
        lambda g: g.WriteScope.create(["a"], "\\Sent"),
        lambda g: g.WriteScope.create(["a"], ["sent"]),
        lambda g: g.WriteScope(
            (
                g.Step(g.WriteVerb.CREATE, "a", use="sent"),
                g.Step(g.WriteVerb.SUBSCRIBE, "a", after=0),
                g.Step(g.WriteVerb.CREATE, "a/b", after=0),
                g.Step(g.WriteVerb.SUBSCRIBE, "a/b", after=2),
            )
        ),
        lambda g: g.WriteScope(
            (
                g.Step(g.WriteVerb.CREATE, "a"),
                g.Step(g.WriteVerb.SUBSCRIBE, "a", after=0, use="sent"),
            )
        ),
        lambda g: g.WriteScope(
            (
                g.Step(g.WriteVerb.DELETE, "a", use="sent"),
                g.Step(g.WriteVerb.UNSUBSCRIBE, "a", after=0),
            )
        ),
        lambda g: g.WriteScope.delete(""),
        lambda g: g.WriteScope.delete("\ud800"),
        lambda g: g.WriteScope(()),
        lambda g: g.WriteScope((g.Step(g.WriteVerb.EXPUNGE, None, (1,)),)),
        lambda g: g.WriteScope((g.Step(g.WriteVerb.DELETE, "a"),)),
        lambda g: g.WriteScope(g.WriteScope.delete("a").steps, source="a"),
        lambda g: g.WriteScope(g.WriteScope.move("a", "b", [1], target_uidvalidity=1).steps),
        lambda g: g.WriteScope(
            (
                g.Step(g.WriteVerb.COPY, "b", (1,)),
                g.Step(g.WriteVerb.STORE_DELETED, None, (1,)),
                g.Step(g.WriteVerb.EXPUNGE, None, (1,), 1),
            ),
            "a",
            1,
        ),
    ],
)
def test_no_other_scope_can_be_built(w: SimpleNamespace, build: Any) -> None:
    with pytest.raises(ValueError):
        build(w.g)


def test_the_special_use_is_on_the_last_create_only(w: SimpleNamespace) -> None:
    steps = w.g.WriteScope.create(["a", "a/b"], "drafts").steps
    assert [(s.verb.name, s.use) for s in steps] == [
        ("CREATE", None),
        ("SUBSCRIBE", None),
        ("CREATE", "drafts"),
        ("SUBSCRIBE", None),
    ]


def test_only_inbox_ignores_case(w: SimpleNamespace) -> None:
    w.g.WriteScope.move("a", "A", [1], target_uidvalidity=1)
    w.g.WriteScope.move("INBOX", "inbox/a", [1], target_uidvalidity=1)


@given(name=st.text(min_size=1, max_size=20))
@settings(deadline=None, max_examples=200)
def test_a_name_is_refused_or_travels_exactly(name: str) -> None:
    with write_modules() as (g, _):
        try:
            encoded = g.wire_name(name)
        except ValueError:
            return
        quoted = b'"' + encoded.replace(b"\\", b"\\\\").replace(b'"', b'\\"') + b'"'
        assert g.parse_write(b"A1 CREATE " + quoted + b"\r\n", TAG).name == encoded


_TOKENS = [
    b"UID",
    b"SELECT",
    b"EXAMINE",
    b"MOVE",
    b"COPY",
    b"STORE",
    b"EXPUNGE",
    b"CLOSE",
    b"CREATE",
    b"DELETE",
    b"SUBSCRIBE",
    b"UNSUBSCRIBE",
    b"SEARCH",
    b"1",
    b"2",
    b"1,2",
    b"1:2",
    b"*",
    b"INBOX",
    b'"INBOX"',
    b'"Trash"',
    b"Trash",
    b"Other",
    b"+FLAGS.SILENT",
    b"+FLAGS",
    b"(\\Deleted)",
    b"(\\Seen)",
    b"{1}",
    b"{1+}",
    b"\r\n",
    b"",
]
_REST = st.one_of(
    st.lists(st.sampled_from(_TOKENS), min_size=1, max_size=6).map(b" ".join),
    st.binary(max_size=30),
)
# Written out here: every write line that may leave a guard whose next step is the move of 1,2.
_ALLOWED_WRITES = re.compile(rb'(?:SELECT ("?)INBOX\1|UID MOVE 1,2 ("?)Trash\2)\r\n')
_READ_VERBS = frozenset(
    b"SEARCH FETCH SORT THREAD NOOP LOGOUT CAPABILITY STARTTLS LOGIN AUTHENTICATE ID "
    b"NAMESPACE LIST LSUB STATUS".split()
)


def _bound_sink(g: Any, s: Any, *, selected: bool) -> Sink:
    imap = make_sink()
    imap.__class__ = type("WriteSink", (s.WriteGuardMixin, Sink), {})
    imap.bind(g.WriteScope.move("INBOX", "Trash", [1, 2], target_uidvalidity=7))  # type: ignore[attr-defined]
    imap._progress.begun = True  # type: ignore[attr-defined]
    imap._progress.selected = selected  # type: ignore[attr-defined]
    return imap


@given(rest=_REST, selected=st.booleans())
@example(rest=b"SELECT INBOX", selected=False)
@example(rest=b'UID MOVE 1,2 "Trash"', selected=True)
@example(rest=b'UID MOVE 1,2 "Trash"', selected=False)
@settings(deadline=None, max_examples=600)
def test_only_the_next_command_of_the_scope_leaves(rest: bytes, selected: bool) -> None:
    with write_modules() as (g, s):
        imap = _bound_sink(g, s, selected=selected)
        line = rest + b"\r\n"
        data = imap._new_tag() + b" " + line
        try:
            imap.send(data)
        except ReadOnlyViolation:
            assert imap.sent == []
            return
        if _ALLOWED_WRITES.fullmatch(line) is None:
            words = rest.split(b" ")
            verb = words[1] if words[0].upper() == b"UID" else words[0]
            assert verb.upper() in _READ_VERBS
        elif b"MOVE" in rest:
            assert selected


@pytest.mark.parametrize("line", [b'SELECT "INBOX"', b'UID MOVE 1,2 "Trash"'])
def test_the_property_guard_admits_the_lines_of_its_scope(line: bytes) -> None:
    with write_modules() as (g, s):
        imap = _bound_sink(g, s, selected=True)
        imap.send(imap._new_tag() + b" " + line + b"\r\n")
        assert len(imap.sent) == 1
        assert _ALLOWED_WRITES.fullmatch(line + b"\r\n")


@pytest.mark.parametrize(
    ("line", "code"),
    [
        (b"A1 NO [TRYCREATE] no", "TRYCREATE"),
        (b"A1 NO [UseAttr] no", "USEATTR"),
        (b"A1 BAD [ClientBug] no", "CLIENTBUG"),
        (b"A1 NO [XSECRET] no", None),
        (b"A1 NO [] no", None),
        (b"A1 NO no [NOPERM]", None),
        (b"* NO [NOPERM] no", None),
        (b"A2 NO [NOPERM] no", None),
        (b"A1 NO [" + b"A" * 40 + b"] no", None),
    ],
)
def test_failure_codes(w: SimpleNamespace, line: bytes, code: str | None) -> None:
    assert w.g.failure_code(line, TAG) == code


@pytest.mark.parametrize(
    ("source", "target", "expected"),
    [
        (b"1,2", b"10,11", {1: 10, 2: 11}),
        (b"1:3", b"10:12", {1: 10, 2: 11, 3: 12}),
        (b"1,1:3", b"10,10:12", {1: 10, 2: 11, 3: 12}),
        (b"1:3,1:3,1", b"10:12,10:12,10", None),
        (b"2", b"11", {2: 11}),
        (b"1,2", b"10", None),
        (b"2:1", b"10:11", None),
        (b"1:2", b"11:10", None),
        (b"1:4294967295", b"1:4294967295", None),
        (b"1,1,1,1,1,1,1", b"1,1,1,1,1,1,1", None),
        (b"4", b"10", None),
        (b"1,1", b"10,11", None),
        (b"1,2", b"10,10", None),
        (b"0", b"10", None),
        (b"1", b"4294967296", None),
        (b"1,", b"10,", None),
        (b"1:2:3", b"10:12", None),
    ],
)
def test_copyuid_sets(
    w: SimpleNamespace, source: bytes, target: bytes, expected: dict[int, int] | None
) -> None:
    code = w.g.CopyUid(b"7", source, target)
    assert w.g.read_copyuid(code, approved=frozenset({1, 2, 3}), uidvalidity=7) == expected
    assert w.g.read_copyuid(code, approved=frozenset({1, 2, 3}), uidvalidity=8) is None
