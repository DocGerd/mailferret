"""``write/folders.py``: the matrix, namespaces, lookup and Trash (A§2.5.6, T-33)."""

from __future__ import annotations

from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest

from mailferret.limits import MAX_FOLDER_NAME_BYTES
from mailferret.query.errors import QueryError
from mailferret.query.folders import FolderEntry, display_name, resolve_folder
from tests.support.write_boxes import ACCOUNT, Box, Harness, Message
from tests.unit.content.timing import assert_scales_linearly
from tests.unit.write.fakes import move_request

USES = ("source", "target", "delete", "create_below", "rename")
ALL = (True,) * 5
NONE = (False,) * 5
KEPT = (True, True, False, True, False)


@pytest.fixture
def view_of(w: SimpleNamespace, box: Box, tmp_path: Any) -> Callable[..., Any]:
    def view(**policy: Any) -> Any:
        harness = Harness(w, box, tmp_path, operations={}, **policy)
        return harness.read(lambda s: w.folders.load_view(s, harness.policy))

    return view


def _allowed(w: SimpleNamespace, view: Any, name: str, operation: str) -> tuple[bool, ...]:
    found = []
    for use in USES:
        try:
            view.check(name, use, operation)
        except w.api.WriteError as error:
            assert error.code == "refused"
            found.append(False)
        else:
            found.append(True)
    return tuple(found)


# name, attributes, then source, target, delete, create below (for a move), rename.
MATRIX = [
    ("INBOX", (), KEPT),
    ("Plain", (), ALL),
    ("Trash", ("\\Trash",), (True, False, False, False, False)),
    ("Sent", ("\\Sent",), KEPT),
    ("Drafts", ("\\Drafts",), KEPT),
    ("Junk", ("\\Junk",), KEPT),
    ("Arch", ("\\Archive",), KEPT),
    ("All", ("\\All",), NONE),
    ("Starred", ("\\Flagged",), NONE),
    ("Important", ("\\Important",), NONE),
    ("Vault", (), NONE),
    ("Vault/sub", (), NONE),
    ("Shared/x", (), NONE),
    ("Closed", ("\\Noselect",), NONE),
    ("Gone", ("\\NonExistent",), NONE),
    ("Leaf", ("\\Noinferiors",), (True, True, True, False, True)),
    ("Trash and more", ("\\Trash", "\\Sent"), (True, False, False, False, False)),
    ("Sent view", ("\\Sent", "\\All"), NONE),
]


def _matrix_box(box: Box) -> None:
    box.folders.clear()
    box.namespaces = ([("", "/")], None, [("Shared/", "/")])
    for name, attributes, _ in MATRIX:
        box.add(name, *attributes)


@pytest.mark.parametrize(("name", "attributes", "expected"), MATRIX)
def test_the_matrix(
    w: SimpleNamespace,
    box: Box,
    view_of: Callable[..., Any],
    name: str,
    attributes: tuple[str, ...],
    expected: tuple[bool, ...],
) -> None:
    _matrix_box(box)
    view = view_of(protected_folders=("Vault",))
    assert _allowed(w, view, name, "move") == expected
    if "\\Trash" in attributes:
        # trash may put into it and nothing else.
        assert _allowed(w, view, name, "trash") == (False, name != "\\Sent", False, False, False)
        assert _allowed(w, view, name, "rename_folder") == NONE
    else:
        assert _allowed(w, view, name, "trash") == expected
        assert _allowed(w, view, name, "rename_folder") == expected


def test_the_configured_trash_is_treated_as_trash(
    w: SimpleNamespace, box: Box, view_of: Callable[..., Any]
) -> None:
    view = view_of(trash_folder="Old")
    assert _allowed(w, view, "Old", "move") == (True, False, False, False, False)
    assert _allowed(w, view, "Old", "trash") == (False, True, False, False, False)


@pytest.mark.parametrize("after", ["\\All", "\\Noselect", "\\Trash"])
def test_attributes_changed_before_the_commit_are_judged_again(
    harness: Harness, box: Box, after: str
) -> None:
    proposal = harness.approved("move", move_request())
    box.folders["Archive"].special = (after,)
    with pytest.raises(harness.w.api.WriteError) as err:
        harness.engine.commit(proposal)
    assert err.value.code == "refused"
    assert box.writes() == []


@pytest.mark.parametrize("attribute", ["\\Noselect", "\\Trash"])
def test_an_attribute_of_the_plain_list_only_is_kept(
    box: Box, view_of: Callable[..., Any], attribute: str
) -> None:
    box.folders["Old"].plain = (attribute,)
    view = view_of()
    assert attribute.lower() in view.entries["Old"].attributes


def test_a_selector_after_an_emoji_does_not_unprotect(
    w: SimpleNamespace, view_of: Callable[..., Any]
) -> None:
    name = "Keep\u2764\ufe0f"
    assert display_name(name)[0] == name
    view = view_of(protected_folders=("Keep\u2764",))
    with pytest.raises(w.api.WriteError):
        view.check_new(f"{name}/sub")


@pytest.mark.parametrize(
    ("lines", "expected"),
    [
        ([("NIL", "INBOX"), ('"/"', "Work")], "/"),
        ([('"."', "Work")], "."),
        ([("NIL", "INBOX"), ("NIL", "Work")], None),
    ],
)
def test_the_delimiter(
    box: Box, view_of: Callable[..., Any], lines: list[tuple[str, str]], expected: str | None
) -> None:
    box.folders.clear()
    box.raw_list = [f'* LIST () {sep} "{name}"\r\n'.encode() for sep, name in lines]
    assert view_of().delimiter == expected


@pytest.mark.parametrize(
    "delimiters", [("/", ".", "."), (None, "/", "."), (".", "/", "/")], ids=str
)
def test_several_delimiters_refuse(
    w: SimpleNamespace,
    box: Box,
    view_of: Callable[..., Any],
    delimiters: tuple[str | None, str, str],
) -> None:
    del box.folders["Trash"]
    for name, delimiter in zip(("INBOX", "Archive", "Old"), delimiters, strict=True):
        box.folders[name].delimiter = delimiter
    view = view_of()
    with pytest.raises(w.api.WriteError) as err:
        _ = view.delimiter
    assert err.value.code == "refused"


def test_special_use_given_only_when_asked_is_merged(
    w: SimpleNamespace, box: Box, view_of: Callable[..., Any]
) -> None:
    box.add("Weg", special=["\\Trash"])
    del box.folders["Trash"]
    view = view_of()
    assert view.is_trash("Weg")
    assert sum(c.startswith("LIST") for c in box.commands()) == 2
    box.server.capabilities.remove("SPECIAL-USE")
    assert not view_of().is_trash("Weg")


@pytest.mark.parametrize("after", [0, 1])
def test_a_failed_list_refuses(
    w: SimpleNamespace, box: Box, view_of: Callable[..., Any], after: int
) -> None:
    box.fail("LIST", "no", after=after)
    with pytest.raises(w.api.WriteError) as err:
        view_of()
    assert err.value.code == "refused"


@pytest.mark.parametrize(
    "line",
    [
        b'* LIST () "/"\r\n',
        b'* LIST () "//" "x"\r\n',
        b'* LIST NIL "/" "x"\r\n',
    ],
)
def test_an_unreadable_list_entry_refuses(
    w: SimpleNamespace, box: Box, view_of: Callable[..., Any], line: bytes
) -> None:
    box.raw_list = [line]
    with pytest.raises(w.api.WriteError) as err:
        view_of()
    assert err.value.code == "refused"


def test_a_dropped_list_is_left_to_the_session(box: Box, view_of: Callable[..., Any]) -> None:
    from mailferret.imap import ConnectionDropped

    box.fail("LIST", "drop_before")
    with pytest.raises(ConnectionDropped):
        view_of()


@pytest.mark.parametrize("kind", ["no", "bad"])
def test_a_failed_namespace_refuses(
    w: SimpleNamespace, box: Box, view_of: Callable[..., Any], kind: str
) -> None:
    box.fail("NAMESPACE", kind)
    with pytest.raises(w.api.WriteError) as err:
        view_of()
    assert err.value.code == "refused"


@pytest.mark.parametrize(
    ("namespaces", "personal", "foreign"),
    [
        (([("", "/")], None, None), ["INBOX", "a", "a/b"], []),
        (
            ([("", "/")], [("Other/", "/")], [("Shared/", "/")]),
            ["a", "Sharedx", "Othersx/y"],
            ["Shared", "Shared/a", "SHARED/a", "other/u", "Sh\u200bared/a"],
        ),
        (([("INBOX.", ".")], None, None), ["INBOX", "INBOX.a"], ["a", "inbox.a", "INBOXa"]),
        (
            ([("INBOX.", ".")], None, [("", ".")]),
            ["INBOX", "INBOX.a", "INBOX.a.b"],
            ["a", "public.a"],
        ),
        # A tie between personal and another class.
        (([("x/", "/")], None, [("x/", "/")]), ["INBOX"], ["x/a", "x", "y"]),
        ((None, None, None), ["INBOX"], ["a"]),
    ],
)
def test_namespace_shapes(
    w: SimpleNamespace,
    box: Box,
    view_of: Callable[..., Any],
    namespaces: Any,
    personal: list[str],
    foreign: list[str],
) -> None:
    box.namespaces = namespaces
    view = view_of()
    assert [n for n in personal if not view.personal(n)] == []
    assert [n for n in foreign if view.personal(n)] == []
    for name in foreign:
        with pytest.raises(w.api.WriteError):
            view.check_new(name)


def test_without_namespace_every_name_is_personal(box: Box, view_of: Callable[..., Any]) -> None:
    box.server.capabilities.remove("NAMESPACE")
    view = view_of()
    assert view.personal("Shared/a") and view.personal_prefix() == ""


def test_prefix_and_delimiter(w: SimpleNamespace, box: Box, view_of: Callable[..., Any]) -> None:
    box.namespaces = ([("INBOX/", "/"), ("x/", "/")], None, None)
    view = view_of()
    assert (view.personal_prefix(), view.delimiter) == ("INBOX/", "/")
    box.namespaces = (None, None, None)
    with pytest.raises(w.api.WriteError):
        view_of().personal_prefix()


def test_new_names_below_a_protected_folder_are_refused_listed_or_not(
    w: SimpleNamespace, view_of: Callable[..., Any]
) -> None:
    view = view_of(protected_folders=("Keep",))
    assert view.notes == ("protected_folder_missing",)
    for name in ("Keep", "Keep/sub", "Ke\u200bep/sub", "Keep\ufe0f/sub"):
        with pytest.raises(w.api.WriteError):
            view.check_new(name)
    view.check_new("Keeper")
    assert view_of(protected_folders=("inbox", "Old")).notes == ()


def test_the_missing_protected_folder_note_reaches_the_proposal(
    w: SimpleNamespace, box: Box, tmp_path: Any
) -> None:
    from tests.unit.write.fakes import operations

    harness = Harness(w, box, tmp_path, operations=operations(w), protected_folders=("Nope",))
    proposed = harness.propose("move", move_request())
    assert proposed.notes == ("protected_folder_missing",)
    stored = harness.store.read_proposal(proposed.proposal_id)
    assert stored is not None
    assert stored.proposal.preview["notes"] == ["protected_folder_missing"]
    assert stored.proposal.account == ACCOUNT


LISTED = [
    ("INBOX", ()),
    ("Inbox", ()),
    ("A", ()),
    ("Tw\u200bin", ()),
    ("Twin", ()),
    ("Sel\ufe0f", ()),
    ("Sel", ()),
    ("Ctl\tname", ()),
    ("Bidi\u202e", ()),
    ("Closed", ("\\Noselect",)),
    ("x" * (MAX_FOLDER_NAME_BYTES + 1), ()),
    ("Entw\u00fcrfe", ()),
    ('q"uote\\', ()),
]
ASKED = [
    *(name for name, _ in LISTED),
    "inbox",
    "Bidi",
    "a",
    "",
    "Sel\ufe0e",
    "A\r\n",
    "In\u200bbox",
    "missing",
]


@pytest.mark.parametrize("asked", ASKED)
def test_lookup_agrees_with_resolve_folder(
    w: SimpleNamespace, box: Box, tmp_path: Any, asked: str
) -> None:
    box.folders.clear()
    for name, attributes in LISTED:
        box.add(name, *attributes)
    harness = Harness(w, box, tmp_path, operations={})

    def both(session: Any) -> tuple[Any, Any]:
        try:
            read: Any = resolve_folder(session, asked)
        except QueryError:
            read = None
        try:
            write: Any = w.folders.load_view(session, harness.policy).find(asked)
        except w.api.WriteError as error:
            assert error.code == "not_found"
            write = None
        return read, write

    read, write = harness.read(both)
    assert read == write


@pytest.mark.parametrize(
    ("marked", "configured", "expected"),
    [
        (["Trash"], None, ("Trash", "server")),
        ([], None, None),
        (["Trash", "Bin"], None, None),
        (["Trash", "Bin"], "Bin", ("Bin", "config")),
        ([], "Old", ("Old", "config")),
        ([], "Nowhere", None),
        (["Trash"], "Vault/Trash", None),
    ],
)
def test_trash_resolution(
    w: SimpleNamespace,
    box: Box,
    view_of: Callable[..., Any],
    marked: list[str],
    configured: str | None,
    expected: tuple[str, str] | None,
) -> None:
    del box.folders["Trash"]
    for name in marked:
        box.add(name, special=["\\Trash"])
    box.add("Vault/Trash")
    view = view_of(trash_folder=configured, protected_folders=("Vault",))
    if expected is None:
        with pytest.raises(w.api.WriteError) as err:
            w.folders.resolve_trash(view)
        assert err.value.code == "refused"
        if configured is None:
            assert "trash_folder" in str(err.value)
    else:
        assert w.folders.resolve_trash(view) == expected


def test_folder_status_needs_every_value(w: SimpleNamespace, box: Box, tmp_path: Any) -> None:
    harness = Harness(w, box, tmp_path, operations={})

    def status(session: Any) -> Any:
        return w.folders.folder_status(session, "Old", ["MESSAGES", "UIDNEXT", "UIDVALIDITY"])

    assert harness.read(status)["MESSAGES"] == 0
    box.script("STATUS", ['* STATUS "Old" (MESSAGES 0 UIDNEXT 1)\r\n', "{tag} OK done\r\n"])
    for _ in range(2):
        with pytest.raises(w.api.WriteError) as err:
            harness.read(status)
        assert err.value.code == "refused"
        box.script("STATUS", ["{tag} NO no\r\n"])


@pytest.mark.parametrize("validity", [0, 2**32])
def test_a_uidvalidity_out_of_range_is_refused(
    w: SimpleNamespace, box: Box, tmp_path: Any, validity: int
) -> None:
    harness = Harness(w, box, tmp_path, operations={})
    box.script("STATUS", [f'* STATUS "Old" (UIDVALIDITY {validity})\r\n', "{tag} OK done\r\n"])
    with pytest.raises(w.api.WriteError) as err:
        harness.read(lambda s: w.folders.folder_status(s, "Old", ["UIDVALIDITY"]))
    assert err.value.code == "refused"


def _status_reply(*lines: str | bytes) -> list[str | bytes]:
    return [*lines, "{tag} OK done\r\n"]


def _messages(w: SimpleNamespace, box: Box, tmp_path: Any, name: str) -> int:
    harness = Harness(w, box, tmp_path, operations={})
    read = harness.read(lambda s: w.folders.folder_status(s, name, ["MESSAGES"]))
    return int(read["MESSAGES"])


@pytest.mark.parametrize(
    ("name", "answer"),
    [
        ("Old", b"Old"),
        ("Old", b'"Old"'),
        ("Old", b"{3}\r\nOld"),
        ("a b", b'"a b"'),
        ('q"b\\s', b'"q\\"b\\\\s"'),
        ("caf\u00e9", b'"caf&AOk-"'),
        ("caf\u00e9", b'"caf\xc3\xa9"'),
        ("caf\u00e9", b"{5}\r\ncaf\xc3\xa9"),
        ("A&B", b"A&-B"),
        ("A&-B", b"A&--B"),
        ("007", b"007"),
        ("42", b"42"),
        ("NIL", b"NIL"),
        ("INBOX", b"inbox"),
        ("INBOX", b'"InBox"'),
    ],
)
def test_a_status_answer_naming_the_folder_counts(
    w: SimpleNamespace, box: Box, tmp_path: Any, name: str, answer: bytes
) -> None:
    box.script("STATUS", _status_reply(b"* STATUS " + answer + b" (MESSAGES 4)\r\n"))
    assert _messages(w, box, tmp_path, name) == 4


@pytest.mark.parametrize(
    ("name", "answers"),
    [
        ("Old", []),
        ("Old", ["Other (MESSAGES 0)"]),
        ("Old", ["old (MESSAGES 0)"]),
        ("Old", ["Old/ (MESSAGES 0)"]),
        ("Old", ["Other (MESSAGES 0)", "Old (MESSAGES 0)"]),
        ("Old", ["Old (MESSAGES 0)", "Other (MESSAGES 0)"]),
        ("Old", ["Old (MESSAGES 3)", "Old (MESSAGES 0)"]),
        ("Old", ["Old (MESSAGES 0 UIDNEXT 1)", "Old (MESSAGES 0)"]),
        ("Old", ["Old (MESSAGES 3 MESSAGES 0)"]),
        ("Old", ["Old (MESSAGES 3 messages 0)"]),
        ("Old", ["Old (MESSAGES 0 MESSAGES)"]),
        ("Old", ["Old (MESSAGES 0) extra"]),
        ("Old", ["Old MESSAGES 0"]),
        ("Old", ["Old", "(MESSAGES 0)"]),
        ("Old", ["(Old) (MESSAGES 0)"]),
        ("Old", ["(MESSAGES 0)"]),
        ("Old", ["", "Old (MESSAGES 0)"]),
        ("7", ["007 (MESSAGES 0)"]),
        ("42", ["042 (MESSAGES 0)"]),
        ("NIL", ["nil (MESSAGES 0)"]),
        ("7(MESSAGES", ["7(MESSAGES 0)"]),
        ("NIL(MESSAGES", ["NIL(MESSAGES 0)"]),
        ("A&B", ["A&B (MESSAGES 0)"]),
        ("A&-B", ["A&-B (MESSAGES 0)"]),
        ("INBOX/x", ["inbox/x (MESSAGES 0)"]),
    ],
)
def test_any_other_status_answer_is_refused(
    w: SimpleNamespace, box: Box, tmp_path: Any, name: str, answers: list[str]
) -> None:
    box.script("STATUS", _status_reply(*(f"* STATUS {a}\r\n" for a in answers)))
    harness = Harness(w, box, tmp_path, operations={})

    def work(session: Any) -> None:
        with pytest.raises(w.api.WriteError) as err:
            w.folders.folder_status(session, name, ["MESSAGES"])
        assert err.value.code == "refused"
        session.noop()

    harness.read(work)
    assert any(line.startswith("STATUS ") for line in box.commands())


def test_a_status_answered_no_is_refused(w: SimpleNamespace, box: Box, tmp_path: Any) -> None:
    box.script("STATUS", ["{tag} NO Old (MESSAGES 0)\r\n"])
    with pytest.raises(w.api.WriteError) as err:
        _messages(w, box, tmp_path, "Old")
    assert err.value.code == "refused"


def test_status_answers_that_agree_count(w: SimpleNamespace, box: Box, tmp_path: Any) -> None:
    line = "* STATUS Old (MESSAGES 4)\r\n"
    box.script("STATUS", _status_reply(line, '* STATUS "Old" (MESSAGES 4)\r\n'))
    assert _messages(w, box, tmp_path, "Old") == 4


def _noop_with_status(box: Box, line: str) -> None:
    """These pin the guard's clearing of imaplib's untagged store."""
    box.server.on("NOOP", lambda _: [line, "{tag} OK done\r\n"])


def test_a_status_line_of_an_earlier_command_is_no_answer(
    w: SimpleNamespace, box: Box, tmp_path: Any
) -> None:
    _noop_with_status(box, "* STATUS Old (MESSAGES 0)\r\n")
    box.script("STATUS", _status_reply())
    harness = Harness(w, box, tmp_path, operations={})

    def work(session: Any) -> Any:
        session.noop()
        return w.folders.folder_status(session, "Old", ["MESSAGES"])

    with pytest.raises(w.api.WriteError) as err:
        harness.read(work)
    assert err.value.code == "refused"


def test_a_status_line_of_an_earlier_command_is_dropped(
    w: SimpleNamespace, box: Box, tmp_path: Any
) -> None:
    _noop_with_status(box, "* STATUS Other (MESSAGES 9)\r\n")
    harness = Harness(w, box, tmp_path, operations={})

    def work(session: Any) -> Any:
        session.noop()
        return w.folders.folder_status(session, "Old", ["MESSAGES"])

    assert harness.read(work) == {"MESSAGES": 0}


_ELSEWHERE = _status_reply('* STATUS "Other" (MESSAGES 0)\r\n')


def _full_folder_answered_for_another(box: Box) -> None:
    box.deliver("Old", Message())
    box.script("STATUS", _ELSEWHERE)


def test_delete_proposal_refuses_the_status_of_another_folder(
    harness: Harness, box: Box, w: SimpleNamespace
) -> None:
    _full_folder_answered_for_another(box)
    with pytest.raises(w.api.WriteError) as err:
        harness.propose("delete_folder", "Old")
    assert err.value.code == "refused"
    assert box.writes() == []


def test_delete_recheck_refuses_the_status_of_another_folder(
    harness: Harness, box: Box, w: SimpleNamespace
) -> None:
    proposal = harness.approved("delete_folder", "Old")
    _full_folder_answered_for_another(box)
    with pytest.raises(w.api.WriteError) as err:
        harness.engine.commit(proposal)
    assert err.value.code == "refused"
    assert box.writes() == []


def test_the_last_status_before_delete_refuses_another_folder(harness: Harness, box: Box) -> None:
    proposal = harness.approved("delete_folder", "Old")
    # The recheck's STATUS is answered truly; the folder changes before the next one.
    box.before(
        "STATUS",
        lambda: box.before("STATUS", lambda: _full_folder_answered_for_another(box)),
    )
    result = harness.engine.commit(proposal)
    assert result.outcome.outcome == "not_done"
    assert result.outcome.notes == ("apply_failed",)
    assert box.writes() == []
    assert "Old" in box.folders


@pytest.mark.parametrize("capability", ["NAMESPACE", "SPECIAL-USE"])
@pytest.mark.parametrize(
    ("operation", "request_"),
    [("move", move_request()), ("create_folder", ("New",)), ("delete_folder", "Old")],
)
def test_a_capability_lost_since_the_proposal_is_state_changed(
    harness: Harness,
    box: Box,
    w: SimpleNamespace,
    operation: str,
    request_: Any,
    capability: str,
) -> None:
    proposal = harness.approved(operation, request_)
    box.server.capabilities.remove(capability)
    with pytest.raises(w.api.WriteError) as err:
        harness.engine.commit(proposal)
    assert err.value.code == "state_changed"
    assert box.writes() == []
    assert harness.audit_lines()[-1]["error_code"] == "state_changed"


def _special_delimiter(box: Box, name: str, delimiter: str | None) -> None:
    """``name`` has ``delimiter`` in ``RETURN (SPECIAL-USE)`` only."""
    listed = box._list

    def relisted(*, special: bool) -> Any:
        folder = box.folders[name]
        old = folder.delimiter
        if special:
            folder.delimiter = delimiter
        lines = listed(special=special)
        folder.delimiter = old
        return lines

    box._list = relisted  # type: ignore[method-assign]


@pytest.mark.parametrize("delimiter", [".", None])
def test_two_delimiters_for_one_folder_are_refused(
    view_of: Callable[..., Any], box: Box, w: SimpleNamespace, delimiter: str | None
) -> None:
    _special_delimiter(box, "Old", delimiter)
    with pytest.raises(w.api.WriteError) as err:
        view_of()
    assert err.value.code == "refused"
    assert str(err.value) == "the folder list cannot be read"


def test_a_non_ascii_delimiter_is_refused(
    view_of: Callable[..., Any], box: Box, w: SimpleNamespace
) -> None:
    for folder in box.folders.values():
        folder.delimiter = None
    box.raw_list.append(b'* LIST () "\xa7" Odd\r\n')
    with pytest.raises(w.api.WriteError) as err:
        view_of()
    assert err.value.code == "refused"
    assert str(err.value) == "the folder list cannot be read"


@pytest.mark.parametrize("delimiter", [b'""', b'"\xc3\xa9"'], ids=["empty", "non-ascii"])
def test_a_namespace_delimiter_that_cannot_be_read_refuses(
    w: SimpleNamespace, box: Box, view_of: Callable[..., Any], delimiter: bytes
) -> None:
    line = b'* NAMESPACE (("" "/")) NIL (("Shared/" ' + delimiter + b"))\r\n"
    box.script("NAMESPACE", [line, "{tag} OK done\r\n"])
    with pytest.raises(w.api.WriteError) as err:
        view_of()
    assert err.value.code == "refused"
    assert "namespaces cannot be read" in str(err.value)


def test_a_namespace_delimiter_of_nil_is_read(box: Box, view_of: Callable[..., Any]) -> None:
    box.script("NAMESPACE", [b'* NAMESPACE (("" NIL)) NIL NIL\r\n', "{tag} OK done\r\n"])
    assert view_of().namespaces[0].delimiter is None


# -- the affected folders of a rename ---------------------------------------------------------


def _tree(box: Box, *names: str) -> None:
    for name in names:
        box.add(name)


def _affected(w: SimpleNamespace, view: Any, source: str = "Work", bound: int = 25) -> Any:
    return w.folders.affected_folders(view, source, bound)


def _rename_refused(
    w: SimpleNamespace, view: Any, source: str = "Work", bound: int = 25, code: str = "refused"
) -> str:
    with pytest.raises(w.api.WriteError) as err:
        _affected(w, view, source, bound)
    assert err.value.code == code
    return str(err.value)


def test_the_source_and_all_below_it(
    w: SimpleNamespace, box: Box, view_of: Callable[..., Any]
) -> None:
    _tree(box, "Work/b/c", "Work", "Work/b", "Work/a", "Workshop", "work", "Other/Work")
    view = view_of()
    assert _affected(w, view) == ("Work", "Work/a", "Work/b", "Work/b/c")
    assert _affected(w, view, "Work/b") == ("Work/b", "Work/b/c")


def test_a_source_that_is_not_listed(w: SimpleNamespace, view_of: Callable[..., Any]) -> None:
    _rename_refused(w, view_of(), "Nope", code="not_found")


def test_a_source_without_a_delimiter(
    w: SimpleNamespace, box: Box, view_of: Callable[..., Any]
) -> None:
    box.add("Work").delimiter = None
    assert "delimiter" in _rename_refused(w, view_of())


def test_the_bound_counts_the_source(
    w: SimpleNamespace, box: Box, view_of: Callable[..., Any]
) -> None:
    _tree(box, "Work", "Work/a", "Work/b")
    view = view_of()
    assert len(_affected(w, view, bound=3)) == 3
    with pytest.raises(w.api.WriteError) as err:
        _affected(w, view, bound=2)
    assert (err.value.code, err.value.limit) == ("limit_exceeded", "L-104")


def test_the_bound_is_checked_before_any_folder_rule(
    w: SimpleNamespace, box: Box, view_of: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    box.add("Work", "\\HasChildren", "\\All")
    _tree(box, "Work/a", "work/x")
    view = view_of(protected_folders=("Work",))

    def check(self: Any, name: str, use: str, operation: str) -> None:
        raise AssertionError("judged")

    monkeypatch.setattr(w.folders.FolderView, "check", check)
    _rename_refused(w, view, bound=1, code="limit_exceeded")


@pytest.mark.parametrize(
    "attribute",
    [
        "\\Sent",
        "\\Drafts",
        "\\Junk",
        "\\Archive",
        "\\Trash",
        "\\All",
        "\\Flagged",
        "\\Important",
        "\\Noselect",
        "\\NonExistent",
    ],
)
@pytest.mark.parametrize("holder", ["Work", "Work/a/b"])
def test_every_affected_folder_passes_the_matrix(
    w: SimpleNamespace, box: Box, view_of: Callable[..., Any], attribute: str, holder: str
) -> None:
    _tree(box, "Work", "Work/a", "Work/a/b")
    box.folders[holder].attributes = (attribute,)
    _rename_refused(w, view_of())


def test_noinferiors_does_not_stop_a_rename(
    w: SimpleNamespace, box: Box, view_of: Callable[..., Any]
) -> None:
    box.add("Work", "\\Noinferiors")
    assert _affected(w, view_of()) == ("Work",)


def test_inbox_is_not_renamed(w: SimpleNamespace, view_of: Callable[..., Any]) -> None:
    assert "INBOX" in _rename_refused(w, view_of(), "INBOX")


def test_a_shared_folder_below_is_refused(
    w: SimpleNamespace, box: Box, view_of: Callable[..., Any]
) -> None:
    _tree(box, "Work", "Work/shared")
    box.namespaces = ([("", "/")], None, [("Work/shared", "/")])
    assert "namespace" in _rename_refused(w, view_of())


def test_has_children_needs_a_listed_child(
    w: SimpleNamespace, box: Box, view_of: Callable[..., Any]
) -> None:
    box.add("Work", "\\HasChildren")
    assert "cannot all be listed" in _rename_refused(w, view_of())
    box.add("Work/a")
    assert _affected(w, view_of()) == ("Work", "Work/a")
    box.folders["Work/a"].attributes = ("\\HasChildren",)
    assert "cannot all be listed" in _rename_refused(w, view_of())


@pytest.mark.parametrize(
    ("other", "delimiter"),
    [
        ("work/x", "/"),
        ("WORK/x", "/"),
        ("Wo\u200brk/x", "/"),
        ("Work\ufe0f/x", "/"),
        ("Work.x", "."),
        ("work.x", "."),
        ("workXa", "X"),
    ],
)
def test_a_folder_below_the_source_only_by_likeness_is_refused(
    w: SimpleNamespace, box: Box, view_of: Callable[..., Any], other: str, delimiter: str
) -> None:
    box.add("Work")
    box.add(other).delimiter = delimiter
    assert "looks like" in _rename_refused(w, view_of())


def test_another_delimiter_named_by_a_namespace_counts(
    w: SimpleNamespace, box: Box, view_of: Callable[..., Any]
) -> None:
    _tree(box, "Work", "Work.x")
    assert _affected(w, view_of()) == ("Work",)
    box.namespaces = ([("", "/")], None, [("Shared.", ".")])
    assert "looks like" in _rename_refused(w, view_of())


def test_a_child_with_another_delimiter_hides_its_children(
    w: SimpleNamespace, box: Box, view_of: Callable[..., Any]
) -> None:
    box.add("Work")
    box.add("Work/a", "\\HasChildren").delimiter = "."
    box.add("Work/a.b").delimiter = "."
    _rename_refused(w, view_of())


@pytest.mark.parametrize(
    "configured",
    ["Work", "work", "Work/gone", "WORK/Gone", "Work/a/gone", "Wo\u200brk/gone"],
)
@pytest.mark.parametrize("key", ["protected_folders", "trash_folder"])
def test_a_config_name_in_the_subtree_is_refused_listed_or_not(
    w: SimpleNamespace, box: Box, view_of: Callable[..., Any], key: str, configured: str
) -> None:
    _tree(box, "Work", "Work/a")
    value: Any = (configured,) if key == "protected_folders" else configured
    assert key in _rename_refused(w, view_of(**{key: value}))


@pytest.mark.parametrize("key", ["protected_folders", "trash_folder"])
def test_a_config_name_beside_the_source_does_not_refuse(
    w: SimpleNamespace, box: Box, view_of: Callable[..., Any], key: str
) -> None:
    _tree(box, "Work", "Work/a")
    value: Any = ("Workshop",) if key == "protected_folders" else "Workshop"
    assert _affected(w, view_of(**{key: value})) == ("Work", "Work/a")


@pytest.mark.parametrize("name", ["Inbox", "inbox", "In\u200bbox", "INBOX\ufe0f"])
def test_a_variant_of_inbox_is_not_renamed(
    w: SimpleNamespace, box: Box, view_of: Callable[..., Any], name: str
) -> None:
    box.add(name)
    view = view_of()
    assert "INBOX cannot be renamed" in _rename_refused(w, view, name)
    with pytest.raises(w.api.WriteError, match="INBOX cannot be renamed"):
        view.check(name, "rename", "rename_folder")


@pytest.mark.parametrize(
    ("child", "attributes", "policy"),
    [
        ("Work/a", (), {}),
        ("Work/a", (), {"protected_folders": ("Work/a",)}),
        ("Work/Bin", (), {"trash_folder": "Work/Bin"}),
        ("Work/Sent", ("\\Sent",), {}),
    ],
    ids=["plain", "protected", "trash", "special-use"],
)
def test_a_source_ending_with_a_delimiter_is_refused(
    w: SimpleNamespace,
    box: Box,
    view_of: Callable[..., Any],
    child: str,
    attributes: tuple[str, ...],
    policy: dict[str, Any],
) -> None:
    box.add("Work/")
    box.add(child, *attributes)
    assert "ends with" in _rename_refused(w, view_of(**policy), "Work/")


@pytest.mark.parametrize("named_by", ["folder", "namespace"])
def test_a_source_ending_with_any_known_delimiter_is_refused(
    w: SimpleNamespace, box: Box, view_of: Callable[..., Any], named_by: str
) -> None:
    box.add("Work.")
    if named_by == "folder":
        box.add("Other").delimiter = "."
    else:
        box.namespaces = ([("", "/")], None, [("Shared.", ".")])
    assert "ends with" in _rename_refused(w, view_of(), "Work.")


@pytest.mark.parametrize("configured", ["WorkXgone", "workxGone"])
@pytest.mark.parametrize("key", ["protected_folders", "trash_folder"])
def test_a_config_name_below_an_uppercase_delimiter_is_refused(
    w: SimpleNamespace, box: Box, view_of: Callable[..., Any], key: str, configured: str
) -> None:
    box.add("Work").delimiter = "X"
    value: Any = (configured,) if key == "protected_folders" else configured
    assert key in _rename_refused(w, view_of(**{key: value}))


# Each with names that resolve to it, or compete with it, once cleaned.
_HOSTILE = (
    "Star\u2605",
    "Star\u2605\ufe0f",
    "\u845b",
    "\u845b\U000e0100",
    "INBOX",
    "inbox",
    "Inbox",
    "INB\ufe0fOX",
    "in\u200bbox",
    "INBOX/a",
    "inbox/a",
    "a",
    "A",
    "a\u200b",
    "a\ufe0f",
    "a\u202eb",
    "ab",
    "x\U000e0100",
    "x",
    "\u200b",
    "",
    "a\r\nb",
    "a\x00",
    "\u3164a",
    "Wo\u200brk",
    "Work",
    "shut",
    "shut\u200b",
    "\u00e9" * MAX_FOLDER_NAME_BYTES,
    "z" * MAX_FOLDER_NAME_BYTES,
)


@pytest.mark.parametrize("unselectable", [(), ("a", "shut", "INBOX")], ids=["all", "some"])
def test_find_answers_as_resolve_folder_over_the_whole_list(
    w: SimpleNamespace, unselectable: tuple[str, ...]
) -> None:
    entries = [
        FolderEntry(
            name,
            display_name(name)[0],
            "/",
            frozenset({"\\noselect"} if name in unselectable else ()),
        )
        for name in _HOSTILE
    ]
    view = w.folders.FolderView(entries, None, w.api.WritePolicy("work", frozenset()))

    class Whole:
        def list_folders(self) -> list[Any]:
            return [
                (tuple(a.encode() for a in sorted(e.attributes)), e.delimiter, e.name)
                for e in entries
            ]

    asked = {*_HOSTILE, *(e.display for e in entries), "iNbOx", "missing", "a\ufe0f\ufe0f"}
    for name in asked:
        try:
            expected: str | None = resolve_folder(Whole(), name)  # type: ignore[arg-type]
        except QueryError:
            expected = None
        try:
            found: str | None = view.find(name)
        except w.api.WriteError as error:
            assert error.code == "not_found"
            found = None
        assert found == expected, ascii(name)


def test_looking_up_every_folder_scales_linearly(w: SimpleNamespace) -> None:
    policy = w.api.WritePolicy("work", frozenset(), protected_folders=("none",))

    def work(count: int) -> None:
        entries = [FolderEntry(f"f{n}", f"f{n}", "/", frozenset()) for n in range(count)]
        view = w.folders.FolderView(entries, None, policy)
        for entry in entries:
            view.check(entry.name, "rename", "rename_folder")
            view.check_new(entry.name + "x")

    assert_scales_linearly(work, 250, 2000)
