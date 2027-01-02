"""``rename_folder`` on the scripted mailbox (A§2.5.6, T-26, T-27, T-32, T-33, T-35)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mailferret.limits import MAX_FOLDER_NAME_BYTES, Limits
from tests.support.write_boxes import CAPABILITIES, Box, Harness, Message

OP = "rename_folder"
TREE = ("Work", "Work/a", "Work/a/b")
NAMED = "names_elsewhere_not_updated"

Make = Callable[..., Harness]


@pytest.fixture
def mailbox(box: Box) -> Box:
    for name in (*TREE, "Work2", "P"):
        box.add(name)
    box.subscribed.update({"Work", "Work/a", "Work2"})
    return box


@pytest.fixture
def make(w: SimpleNamespace, mailbox: Box, tmp_path: Path) -> Make:
    def factory(on: Box | None = None, **policy: Any) -> Harness:
        made = Harness(w, on or mailbox, tmp_path, **policy)
        assert made.operations[OP] is w.rename_folder.OPERATION
        return made

    return factory


@pytest.fixture
def harness(make: Make) -> Harness:
    return make()


def _request(harness: Harness, folder: str = "Work", new_name: str | None = None, **kw: Any) -> Any:
    return harness.w.rename_folder.RenameRequest(folder, new_name, **kw)


def _propose(harness: Harness, folder: str = "Work", new_name: str | None = None, **kw: Any) -> Any:
    return harness.propose(OP, _request(harness, folder, new_name, **kw))


def _approved(
    harness: Harness, folder: str = "Work", new_name: str | None = None, **kw: Any
) -> str:
    return harness.approved(OP, _request(harness, folder, new_name, **kw))


def _pairs(proposed: Any) -> list[tuple[str, str]]:
    return [(f.name, f.new_name) for f in proposed.folders]


def _not_proposed(
    harness: Harness,
    rule: str,
    folder: str = "Work",
    new_name: str | None = None,
    *,
    code: str = "refused",
    limit: str | None = None,
    **kw: Any,
) -> None:
    files = harness.files()
    with pytest.raises(harness.w.api.WriteError) as caught:
        _propose(harness, folder, new_name, **kw)
    assert (caught.value.code, caught.value.limit) == (code, limit), str(caught.value)
    assert rule in str(caught.value)
    assert harness.box.writes() == []
    assert harness.files() == files


def _not_committed(harness: Harness, proposal: str, code: str, rule: str = "") -> None:
    with pytest.raises(harness.w.api.WriteError) as caught:
        harness.engine.commit(proposal)
    assert caught.value.code == code, str(caught.value)
    assert rule in str(caught.value)
    assert harness.box.writes() == []
    last = harness.audit_lines()[-1]
    assert (last["event"], last["outcome"], last["error_code"]) == ("result", "not_done", code)


def _commit(harness: Harness, proposal: str) -> Any:
    before = harness.box.server.connections
    result = harness.engine.commit(proposal).outcome
    assert harness.box.server.connections == before + 1
    writes = harness.box.writes()
    assert len(writes) == len(set(writes))
    return result


def _states(result: Any) -> list[str]:
    return [folder.state for folder in result.folders]


def _last_connection(box: Box) -> list[str]:
    return box.commands(max(c.conn for c in box.server.commands))


def _prefixed(make_box: Any) -> Box:
    box: Box = make_box(delimiter=".")
    box.namespaces = ([("INBOX.", ".")], None, None)
    box.add("INBOX.Trash", special=["\\Trash"])
    for name in ("INBOX.a", "INBOX.a.b", "INBOX.p"):
        box.add(name)
    return box


# -- the request, before any command ---------------------------------------------------------


@pytest.mark.parametrize(
    ("new_name", "kw", "code", "limit"),
    [
        ("x", {"new_parent": "P", "to_top_level": True}, "invalid_input", None),
        (None, {}, "invalid_input", None),
        *[
            (bad, {}, "invalid_input", None)
            for bad in ("", ".", "..", "~a", " a", "a ", 'a"', "a\\", "a*", "a%", "a\r\nb")
        ],
        *[
            (bad, {}, "invalid_input", None)
            for bad in ("a\x1b[2J", "a\u2028", "a\u200b", "a\u202e", "e\u0301", "a\ud800")
        ],
        ("x" * (MAX_FOLDER_NAME_BYTES + 1), {}, "limit_exceeded", "L-41"),
    ],
)
def test_what_needs_no_server_is_checked_before_any_command(
    harness: Harness, new_name: str | None, kw: dict[str, Any], code: str, limit: str | None
) -> None:
    _not_proposed(harness, "", "Work", new_name, code=code, limit=limit, **kw)
    assert not any(line.startswith(("LIST", "STATUS")) for line in harness.box.commands())


@pytest.mark.parametrize(
    ("folder", "new_name", "kw"),
    [
        ("Work", "Work", {}),
        ("Work", None, {"to_top_level": True}),
        ("Work/a", None, {"new_parent": "Work"}),
        ("Work", None, {"new_parent": "Work"}),
        ("Work", None, {"new_parent": "Work/a"}),
        ("Work", "z", {"new_parent": "Work/a/b"}),
        ("Work/a", "a", {}),
    ],
)
def test_a_target_equal_to_or_below_the_source_is_invalid_input(
    harness: Harness, folder: str, new_name: str | None, kw: dict[str, Any]
) -> None:
    _not_proposed(harness, "itself or below", folder, new_name, code="invalid_input", **kw)


@pytest.mark.parametrize("new_name", ["a/b", "Work/x"])
def test_a_delimiter_in_the_new_name(harness: Harness, new_name: str) -> None:
    _not_proposed(harness, "delimiter", "Work", new_name, code="invalid_input")


@pytest.mark.parametrize("level", ["~x", "x*", "x "])
def test_the_kept_level_passes_the_refusal_list(harness: Harness, mailbox: Box, level: str) -> None:
    mailbox.add(f"Work2/{level}")
    _not_proposed(harness, "not allowed", f"Work2/{level}", code="invalid_input", new_parent="P")


def test_a_namespace_delimiter_in_the_kept_level(harness: Harness, mailbox: Box) -> None:
    mailbox.namespaces = ([("", "/")], [("#other.", ".")], None)
    mailbox.add("Work2/x.y")
    _not_proposed(harness, "delimiter", "Work2/x.y", code="invalid_input", new_parent="P")


def test_a_hash_is_refused_at_the_top_level_only(harness: Harness, mailbox: Box) -> None:
    _not_proposed(harness, "not allowed", "Work", "#news", code="invalid_input")
    mailbox.add("Work2/#x")
    _not_proposed(harness, "not allowed", "Work2/#x", code="invalid_input", to_top_level=True)
    assert _propose(harness, "Work2/#x", new_parent="P").count == 1
    assert _propose(harness, "Work/a", "#news").count == 2


# -- limits ----------------------------------------------------------------------------------


def test_a_child_alone_over_l41(
    w: SimpleNamespace, harness: Harness, mailbox: Box, monkeypatch: pytest.MonkeyPatch
) -> None:
    child = "c" * (MAX_FOLDER_NAME_BYTES - 10)
    mailbox.add(f"Work2/{child}")

    def below_trash(view: Any, name: str) -> bool:
        raise AssertionError("scanned")

    monkeypatch.setattr(w.rename_folder, "below_trash", below_trash)
    _not_proposed(harness, "too long", "Work2", "n" * 20, code="limit_exceeded", limit="L-41")


def test_one_folder_over_l104_is_refused_before_any_status(make: Make, mailbox: Box) -> None:
    harness = make(max_rename_folders=2)
    _not_proposed(harness, "too many", "Work", "Job", code="limit_exceeded", limit="L-104")
    assert not any(line.startswith(("STATUS", "LSUB")) for line in mailbox.commands())


def test_l104_folders_are_renamed(make: Make) -> None:
    harness = make(max_rename_folders=3)
    assert _commit(harness, _approved(harness, "Work", "Job")).outcome == "done"


# -- the plan --------------------------------------------------------------------------------


def test_a_rename_in_place_takes_the_folders_below(harness: Harness, mailbox: Box) -> None:
    proposed = _propose(harness, "Work", "Job")
    assert _pairs(proposed) == [("Work", "Job"), ("Work/a", "Job/a"), ("Work/a/b", "Job/a/b")]
    assert (proposed.count, proposed.method, proposed.notes) == (3, "in_place", (NAMED,))
    assert proposed.uidvalidity is None
    assert mailbox.writes() == []


@pytest.mark.parametrize(
    ("kw", "new_name", "target", "method"),
    [
        ({}, "z", "Work/z", "in_place"),
        ({"new_parent": "Work"}, "z", "Work/z", "in_place"),
        ({"new_parent": "P"}, None, "P/a", "new_parent"),
        ({"new_parent": "P"}, "z", "P/z", "new_parent"),
        ({"to_top_level": True}, None, "a", "new_parent"),
    ],
)
def test_where_the_folder_goes(
    harness: Harness, kw: dict[str, Any], new_name: str | None, target: str, method: str
) -> None:
    proposed = _propose(harness, "Work/a", new_name, **kw)
    assert (_pairs(proposed)[0], proposed.method) == (("Work/a", target), method)


def test_the_top_level_is_below_the_personal_prefix(make: Make, make_box: Any) -> None:
    box = _prefixed(make_box)
    harness = make(box)
    proposed = _propose(harness, "INBOX.a.b", to_top_level=True)
    assert (_pairs(proposed), proposed.method) == ([("INBOX.a.b", "INBOX.b")], "new_parent")
    _not_proposed(harness, "itself or below", "INBOX.a", code="invalid_input", to_top_level=True)
    assert _commit(harness, _approved(harness, "INBOX.a", "z")).outcome == "done"
    assert 'RENAME "INBOX.a" "INBOX.z"' in box.writes()


@pytest.mark.parametrize("kw", [{"to_top_level": True}, {}])
def test_the_prefix_folder_must_allow_a_child(
    make: Make, make_box: Any, kw: dict[str, Any]
) -> None:
    box = _prefixed(make_box)
    box.folders["INBOX"].attributes = ("\\Noinferiors",)
    folder, new_name = ("INBOX.a.b", None) if kw else ("INBOX.a", "z")
    _not_proposed(make(box), "allows no folders", folder, new_name, **kw)


def test_the_prefix_folder_must_be_listed(make: Make, mailbox: Box) -> None:
    mailbox.namespaces = ([("u/", "/")], None, None)
    mailbox.add("u/x/y")
    _not_proposed(make(), "namespace's folder", "u/x/y", to_top_level=True)


@pytest.mark.parametrize("new_name", ["INBOX", "inbox"])
@pytest.mark.parametrize(
    ("folder", "kw"),
    [
        ("INBOX.a", {}),
        ("INBOX.a.b", {"new_parent": "INBOX"}),
        ("INBOX.a", {"to_top_level": True}),
    ],
    ids=["in-place", "new-parent", "to-top-level"],
)
def test_no_top_level_name_looks_like_the_prefix_folder(
    make: Make, make_box: Any, folder: str, kw: dict[str, Any], new_name: str
) -> None:
    _not_proposed(make(_prefixed(make_box)), "looks like", folder, new_name, **kw)


def test_a_hash_is_refused_below_the_personal_prefix(make: Make, make_box: Any) -> None:
    harness = make(_prefixed(make_box))
    _not_proposed(harness, "not allowed", "INBOX.a", "#x", code="invalid_input")


def test_a_prefix_that_spells_inbox_differently(make: Make, make_box: Any) -> None:
    box: Box = make_box(delimiter=".")
    box.namespaces = ([("Inbox.", ".")], None, None)
    box.add("Inbox.a")
    box.folders["INBOX"].attributes = ("\\Noinferiors",)
    _not_proposed(make(box), "allows no folders", "Inbox.a", "z")


# -- the parent ------------------------------------------------------------------------------


def test_the_present_parent_must_be_listed(harness: Harness, mailbox: Box) -> None:
    mailbox.add("gone/x")
    _not_proposed(harness, "not listed", "gone/x", "y")


@pytest.mark.parametrize(
    ("attribute", "rule"),
    [("\\Noinferiors", "below it"), ("\\Noselect", "selected"), ("\\All", "virtual")],
)
@pytest.mark.parametrize("present", [True, False], ids=["present", "new"])
def test_the_parent_passes_the_matrix(
    harness: Harness, mailbox: Box, attribute: str, rule: str, present: bool
) -> None:
    mailbox.folders["P"].attributes = (attribute,)
    mailbox.add("P/child")
    if present:
        _not_proposed(harness, rule, "P/child", "z")
    elif attribute == "\\Noselect":
        _not_proposed(harness, "no folder answers", "Work", code="not_found", new_parent="P")
    else:
        _not_proposed(harness, rule, "Work", new_parent="P")


@pytest.mark.parametrize("parent", ["Trash", "Trash/sub", "Shared/sub", "Secret/sub"])
def test_a_new_parent_that_is_forbidden(make: Make, mailbox: Box, parent: str) -> None:
    mailbox.namespaces = ([("", "/")], None, [("Shared/", "/")])
    for name in ("Trash/sub", "Shared", "Shared/sub", "Secret", "Secret/sub"):
        mailbox.add(name)
    harness = make(protected_folders=("Secret",))
    rule = {"Trash": "Trash folder", "Trash/sub": "Trash", "Shared/sub": "personal"}.get(
        parent, "protected"
    )
    _not_proposed(harness, rule, "Work", new_parent=parent)


def test_an_unlisted_new_parent(harness: Harness) -> None:
    _not_proposed(harness, "no folder answers", code="not_found", new_parent="nothing")


@pytest.mark.parametrize("listed", [True, False])
def test_a_new_parent_that_ends_in_a_delimiter(
    harness: Harness, mailbox: Box, listed: bool
) -> None:
    if listed:
        mailbox.add("P/")
    _not_proposed(harness, "ends with a hierarchy delimiter", new_parent="P/")


def test_a_present_parent_that_ends_in_a_delimiter(harness: Harness, mailbox: Box) -> None:
    mailbox.add("P/")
    mailbox.add("P//x")
    _not_proposed(harness, "ends with a hierarchy delimiter", "P//x", "y")


def test_a_parent_without_a_delimiter_allows_nothing_below(harness: Harness, mailbox: Box) -> None:
    mailbox.folders["P"].delimiter = None
    _not_proposed(harness, "no folders below", new_parent="P")


# -- Trash -----------------------------------------------------------------------------------


def test_a_change_of_parent_needs_a_named_trash(make: Make, mailbox: Box) -> None:
    del mailbox.folders["Trash"]
    harness = make()
    _not_proposed(harness, "trash_folder", new_parent="P")
    _not_proposed(harness, "trash_folder", "Work/a", to_top_level=True)
    assert _propose(harness, "Work", "Job").method == "in_place"


_OTHERS = pytest.mark.parametrize("slot", [1, 2], ids=["other-users", "shared"])


def _trash_elsewhere(box: Box, slot: int) -> None:
    spaces: list[list[tuple[str, str]] | None] = [[("", "/")], None, None]
    spaces[slot] = [("Shared/", "/")]
    box.namespaces = tuple(spaces)
    box.add("Shared/Trash", special=["\\Trash"])


@_OTHERS
def test_a_trash_outside_the_personal_namespace_does_not_count(
    make: Make, mailbox: Box, slot: int
) -> None:
    del mailbox.folders["Trash"]
    _trash_elsewhere(mailbox, slot)
    harness = make()
    _not_proposed(harness, "trash_folder", new_parent="P")
    _not_proposed(harness, "trash_folder", "Work/a", to_top_level=True)
    assert _propose(harness, "Work", "Job").method == "in_place"


@_OTHERS
def test_a_personal_trash_counts_beside_one_elsewhere(make: Make, mailbox: Box, slot: int) -> None:
    _trash_elsewhere(mailbox, slot)
    assert _propose(make(), new_parent="P").method == "new_parent"


def test_the_personal_trash_is_gone_at_the_recheck(make: Make, mailbox: Box) -> None:
    _trash_elsewhere(mailbox, 2)
    harness = make()
    proposal = _approved(harness, new_parent="P")
    mailbox.folders["Trash"].special = ()
    _not_committed(harness, proposal, "refused", "trash_folder")


def test_without_namespace_any_listed_trash_counts(make: Make, make_box: Any) -> None:
    box: Box = make_box(tuple(c for c in CAPABILITIES if c != "NAMESPACE"))
    for name in ("Shared/Trash", "Work", "P"):
        box.add(name, special=["\\Trash"] if name == "Shared/Trash" else [])
    box.namespaces = ([("", "/")], None, [("Shared/", "/")])
    assert _propose(make(box), new_parent="P").method == "new_parent"


def test_a_configured_trash_that_matches_nothing_is_named_and_noted(
    make: Make, mailbox: Box
) -> None:
    del mailbox.folders["Trash"]
    harness = make(trash_folder="Bin")
    proposed = _propose(harness, "Work", new_parent="P")
    assert proposed.notes == (NAMED, "trash_folder_missing")


@pytest.mark.parametrize("configured", ["Trash", "trash", None])
def test_a_trash_that_is_listed_has_no_note(make: Make, configured: str | None) -> None:
    proposed = _propose(make(trash_folder=configured), "Work", "Job")
    # ``trash`` differs in case from ``Trash``, as ``FolderView.is_trash`` reads it.
    expected = (NAMED, "trash_folder_missing") if configured == "trash" else (NAMED,)
    assert proposed.notes == expected


@pytest.mark.parametrize("folder", ["Trash/x", "Trash/x/y"])
@pytest.mark.parametrize("configured", [True, False])
def test_no_rename_within_trash(make: Make, mailbox: Box, folder: str, configured: bool) -> None:
    mailbox.add("Trash/x")
    mailbox.add("Trash/x/y")
    if configured:
        mailbox.folders["Trash"].special = ()
    harness = make(trash_folder="Trash" if configured else None)
    _not_proposed(harness, "Trash folder", folder, "z")


def test_a_folder_moves_out_of_trash(harness: Harness, mailbox: Box) -> None:
    mailbox.add("Trash/x")
    proposed = _propose(harness, "Trash/x", to_top_level=True)
    assert _pairs(proposed) == [("Trash/x", "x")]


def test_a_child_that_lands_below_the_configured_trash(make: Make, mailbox: Box) -> None:
    mailbox.add("Work2/x")
    mailbox.add("Work2/x/y/z")
    harness = make(trash_folder="Job/x/y")
    _not_proposed(harness, "within or into the Trash", "Work2", "Job")


# -- the new names ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("listed", "new_name"),
    [
        ("Job", "Job"),
        ("job", "Job"),
        ("Jo\u200bb", "Job"),
        (None, "WORK"),
        (None, "work"),
        ("Job/x", "Job"),
        ("JOB/x", "Job"),
        ("INBOX", "inbox"),
    ],
)
def test_a_name_that_is_taken(
    harness: Harness, mailbox: Box, listed: str | None, new_name: str
) -> None:
    if listed and listed != "INBOX":
        mailbox.add(listed)
    _not_proposed(harness, "new name", "Work", new_name)


def test_a_child_that_would_be_protected(make: Make) -> None:
    _not_proposed(make(protected_folders=("Job/a",)), "protected", "Work", "Job")


def test_a_child_that_would_take_the_name_of_trash_folder(make: Make) -> None:
    _not_proposed(make(trash_folder="job/A"), "name of trash_folder", "Work", "Job")


def test_a_new_name_in_another_namespace(harness: Harness, mailbox: Box) -> None:
    mailbox.namespaces = ([("", "/")], None, [("J", "/")])
    _not_proposed(harness, "personal namespace", "Work", "Job")


# -- the folders that go along ---------------------------------------------------------------

_KEPT = ("\\Sent", "\\Drafts", "\\Junk", "\\Archive")
_ATTRIBUTES = [
    *[(a, "special-use") for a in _KEPT],
    *[(a, "virtual view") for a in ("\\All", "\\Flagged", "\\Important")],
    ("\\Trash", "Trash folder"),
]


@pytest.mark.parametrize("name", ["Work", "Work/a/b"], ids=["source", "below"])
@pytest.mark.parametrize(("attribute", "rule"), _ATTRIBUTES)
def test_an_attribute_anywhere_in_the_subtree(
    harness: Harness, mailbox: Box, name: str, attribute: str, rule: str
) -> None:
    mailbox.folders[name].attributes = (attribute,)
    _not_proposed(harness, rule, "Work", "Job")


@pytest.mark.parametrize("attribute", ["\\Noselect", "\\NonExistent"])
def test_an_unselectable_folder(harness: Harness, mailbox: Box, attribute: str) -> None:
    mailbox.folders["Work/a"].attributes = (attribute,)
    _not_proposed(harness, "selected", "Work", "Job")
    mailbox.folders["Work"].attributes = (attribute,)
    _not_proposed(harness, "no folder answers", "Work", "Job", code="not_found")


@pytest.mark.parametrize("wanted", ["Work", "Work/a/b"], ids=["source", "below"])
def test_a_protected_folder(make: Make, wanted: str) -> None:
    _not_proposed(make(protected_folders=(wanted,)), "protected_folders", "Work", "Job")


@pytest.mark.parametrize("wanted", ["Work", "Work/not-listed"])
def test_a_configured_trash_in_the_subtree(make: Make, wanted: str) -> None:
    _not_proposed(make(trash_folder=wanted), "trash_folder", "Work", "Job")


@pytest.mark.parametrize("shared", ["Work/", "Work/a/"])
def test_a_shared_folder(harness: Harness, mailbox: Box, shared: str) -> None:
    mailbox.namespaces = ([("", "/")], None, [(shared, "/")])
    _not_proposed(harness, "personal namespace", "Work", "Job")


@pytest.mark.parametrize("name", ["INBOX", "inbox", "Inbox"])
def test_inbox_is_not_renamed(harness: Harness, name: str) -> None:
    _not_proposed(harness, "INBOX cannot be renamed", name, "Job")


def test_a_special_use_given_only_on_request(harness: Harness, mailbox: Box) -> None:
    mailbox.folders["Work/a"].special = ("\\Sent",)
    _not_proposed(harness, "special-use", "Work", "Job")


def test_haschildren_without_a_listed_child(harness: Harness, mailbox: Box) -> None:
    mailbox.folders["Work2"].attributes = ("\\HasChildren",)
    _not_proposed(harness, "cannot all be listed", "Work2", "Job")


def test_a_source_without_a_delimiter(harness: Harness, mailbox: Box) -> None:
    mailbox.folders["Work2"].delimiter = None
    _not_proposed(harness, "no hierarchy delimiter", "Work2", "Job")


def test_a_source_that_ends_in_a_delimiter(harness: Harness, mailbox: Box) -> None:
    mailbox.add("Work2/")
    _not_proposed(harness, "ends with a hierarchy delimiter", "Work2/", "Job")
    _not_proposed(harness, "ends with a hierarchy delimiter", "Work2/", new_parent="P")


@pytest.mark.parametrize("listed", [True, False])
@pytest.mark.parametrize(
    ("prefix", "folder", "new_name"),
    [
        ("Work2/", "Work2", "Job"),
        ("work2/", "Work2", "Job"),
        ("Work/a/sh/", "Work", "Job"),
        ("Job/", "Work2", "Job"),
        ("Job/a/", "Work", "Job"),
    ],
    ids=["itself", "folded", "below", "taken", "taken-by-a-child"],
)
def test_no_namespace_prefix_folder_is_moved_or_taken(
    make: Make, mailbox: Box, prefix: str, folder: str, new_name: str, listed: bool
) -> None:
    # A personal one, so that no matrix or namespace rule answers first.
    mailbox.namespaces = ([("", "/"), (prefix, "/")], None, None)
    bare = prefix.removesuffix("/")
    if listed and folder == "Work" and bare == "Work/a/sh":
        mailbox.add(bare)
    _not_proposed(make(), "namespace prefix", folder, new_name)


def test_a_prefix_folder_below_by_its_own_delimiter(make: Make, mailbox: Box) -> None:
    mailbox.namespaces = ([("", "/"), ("Work.sh.", ".")], None, None)
    _not_proposed(make(), "namespace prefix", "Work", "Job")


def test_the_personal_prefix_folder_at_proposal_and_recheck(make: Make, mailbox: Box) -> None:
    mailbox.add("mine")
    mailbox.add("mine/x")
    mailbox.namespaces = ([("mine/", "/")], None, None)
    harness = make()
    _not_proposed(harness, "namespace prefix", "mine", "Job")

    mailbox.namespaces = ([("", "/")], None, None)
    proposal = _approved(harness, "mine", "Job")
    mailbox.namespaces = ([("", "/"), ("mine/", "/")], None, None)
    _not_committed(harness, proposal, "refused", "namespace prefix")


# -- the recheck (T-27) ----------------------------------------------------------------------


def _drop(box: Box, *names: str) -> None:
    for name in names:
        del box.folders[name]


_CHANGES: dict[str, Callable[[Box], Any]] = {
    "child_added": lambda b: b.add("Work/c"),
    "protected_child_added": lambda b: b.add("Work/c", "\\Sent"),
    "child_removed": lambda b: _drop(b, "Work/a/b"),
    "child_recreated": lambda b: b.recreate("Work/a"),
    "source_recreated": lambda b: b.recreate("Work"),
    "source_removed": lambda b: _drop(b, *TREE),
    "target_appeared": lambda b: b.add("P/Work"),
    "target_look_alike": lambda b: b.add("P/work"),
    "folder_below_target": lambda b: b.add("P/Work/x"),
    "parent_vanished": lambda b: _drop(b, "P"),
    "subscription_added": lambda b: b.subscribed.add("Work/a/b"),
    "subscription_removed": lambda b: b.subscribed.discard("Work/a"),
    "delimiter_gone": lambda b: setattr(b.folders["Work"], "delimiter", None),
    "prefix_changed": lambda b: setattr(b, "namespaces", ([("P/", "/")], None, None)),
}


@pytest.mark.parametrize("change", _CHANGES)
def test_a_bound_fact_that_differs_is_state_changed(
    harness: Harness, mailbox: Box, change: str
) -> None:
    proposal = _approved(harness, "Work", new_parent="P")
    _CHANGES[change](mailbox)
    _not_committed(harness, proposal, "state_changed")


def test_more_folders_than_l104_since_the_proposal_is_state_changed(
    make: Make, mailbox: Box
) -> None:
    harness = make(max_rename_folders=3)
    proposal = _approved(harness, "Work", "Job")
    mailbox.add("Work/c")
    _not_committed(harness, proposal, "state_changed")


def test_mail_that_arrives_is_no_difference(harness: Harness, mailbox: Box) -> None:
    proposal = _approved(harness, "Work", "Job")
    mailbox.deliver("Work/a", Message())
    assert _commit(harness, proposal).outcome == "done"


@pytest.mark.parametrize(
    ("change", "rule"),
    [
        (lambda b: setattr(b.folders["P"], "attributes", ("\\Noinferiors",)), "below it"),
        (lambda b: setattr(b.folders["Trash"], "special", ()), "trash_folder"),
        (lambda b: setattr(b.folders["Work/a"], "attributes", ("\\Sent",)), "special-use"),
    ],
    ids=["parent", "trash", "child"],
)
def test_a_rule_broken_since_the_proposal(
    harness: Harness, mailbox: Box, change: Callable[[Box], Any], rule: str
) -> None:
    proposal = _approved(harness, "Work", new_parent="P")
    change(mailbox)
    _not_committed(harness, proposal, "refused", rule)


def test_a_namespace_delimiter_that_appears_in_the_name(harness: Harness, mailbox: Box) -> None:
    proposal = _approved(harness, "Work", "a.b")
    mailbox.namespaces = ([("", "/")], [("#other.", ".")], None)
    _not_committed(harness, proposal, "refused", "delimiter")


def test_the_recheck_reads_status_and_lsub_before_list(harness: Harness, mailbox: Box) -> None:
    proposal = _approved(harness, "Work", "Job")
    _commit(harness, proposal)
    lines = [line.split(" ", 1)[0] for line in _last_connection(mailbox)]
    start = lines.index("STATUS")
    assert lines[start : lines.index("RENAME") + 1] == [
        "STATUS",
        "STATUS",
        "STATUS",
        "LSUB",
        "LIST",
        "LIST",
        "NAMESPACE",
        "RENAME",
    ]
    # The read-back is the next command.
    assert lines[lines.index("RENAME") + 1] == "LIST"
    assert "SELECT" not in lines and "EXAMINE" not in lines


def test_a_status_that_fails_for_a_listed_folder_is_refused(harness: Harness, mailbox: Box) -> None:
    proposal = _approved(harness, "Work", "Job")
    mailbox.fail("STATUS", "no", after=1)
    _not_committed(harness, proposal, "refused", "status")
    assert "LSUB" in " ".join(_last_connection(mailbox))


def test_a_changed_fact_wins_over_a_failed_status(harness: Harness, mailbox: Box) -> None:
    proposal = _approved(harness, "Work", "Job")
    mailbox.fail("STATUS", "no")
    mailbox.subscribed.clear()
    _not_committed(harness, proposal, "state_changed")


@pytest.mark.parametrize("command", ["LSUB", "LIST"])
def test_a_failed_listing_is_refused(harness: Harness, mailbox: Box, command: str) -> None:
    proposal = _approved(harness, "Work", "Job")
    mailbox.fail(command, "no")
    _not_committed(harness, proposal, "refused")


@pytest.mark.parametrize("failure", ["no", "unreadable"])
def test_an_lsub_that_cannot_be_read_refuses_the_proposal(
    harness: Harness, mailbox: Box, failure: str
) -> None:
    if failure == "no":
        mailbox.fail("LSUB", "no")
    else:
        mailbox.script("LSUB", ['* LSUB () "/"\r\n', "{tag} OK done\r\n"])
    _not_proposed(harness, "subscribed", "Work", "Job")


@pytest.mark.parametrize(
    "line",
    ['* LSUB () "//" "Work"\r\n', '* LSUB () "/" "Work" x y z\r\n'],
    ids=["two-character-delimiter", "shifted"],
)
def test_a_malformed_lsub_line_that_parses_is_refused(
    harness: Harness, mailbox: Box, line: str
) -> None:
    mailbox.script("LSUB", [line, "{tag} OK done\r\n"])
    _not_proposed(harness, "subscribed", "Work", "Job")


def test_only_names_that_list_shows_count_as_subscribed(harness: Harness, mailbox: Box) -> None:
    mailbox.subscribed.add("Work/gone")
    proposal = _approved(harness, "Work", "Job")
    mailbox.subscribed.add("Work/other")
    assert _commit(harness, proposal).outcome == "done"


# -- apply -----------------------------------------------------------------------------------


def test_the_commit_renames_and_moves_the_subscriptions(harness: Harness, mailbox: Box) -> None:
    result = _commit(harness, _approved(harness, "Work", "Job"))
    assert mailbox.writes() == [
        'RENAME "Work" "Job"',
        'SUBSCRIBE "Job"',
        'SUBSCRIBE "Job/a"',
        'UNSUBSCRIBE "Work"',
        'UNSUBSCRIBE "Work/a"',
    ]
    assert (result.outcome, result.notes) == ("done", ())
    assert [(f.name, f.new_name, f.state) for f in result.folders] == [
        ("Work", "Job", "renamed"),
        ("Work/a", "Job/a", "renamed"),
        ("Work/a/b", "Job/a/b", "renamed"),
    ]
    assert mailbox.subscribed == {"Job", "Job/a", "Work2"}


@pytest.mark.parametrize("new_name", ["a&b", "x {3}", "B\u00fcro"])
def test_a_new_name_goes_out_quoted_and_encoded(
    harness: Harness, mailbox: Box, new_name: str
) -> None:
    wire = {"a&b": "a&-b", "B\u00fcro": "B&APw-ro"}.get(new_name, new_name)
    assert _commit(harness, _approved(harness, "P", new_name)).outcome == "done"
    assert mailbox.writes() == [f'RENAME "P" "{wire}"']


def _leave(*names: str) -> Callable[[Box], Any]:
    return lambda box: box.rename_leaves.update(names)


def _when_renaming(change: Callable[[Box], Any]) -> Callable[[Box], Any]:
    """After the recheck's LIST, before the server renames."""
    return lambda box: box.before("RENAME", lambda: change(box))


def _after_renaming(change: Callable[[Box], Any]) -> Callable[[Box], Any]:
    return _when_renaming(lambda box: box.before("LIST", lambda: change(box)))


def _third(box: Box) -> None:
    box.rename_third_name = "P/Job"


def _unselectable(box: Box) -> None:
    box.rename_unselectable = True


EXTRA = "unexpected_folder_listed"
# name: (what the server does, outcome after OK, after NO, note)
_TABLE: dict[str, tuple[Callable[[Box], Any], str, str, str | None]] = {
    "all_renamed": (lambda b: None, "done", "unknown", None),
    "child_left": (_leave("Work/a/b"), "partial", "partial", None),
    "source_left": (_leave("Work"), "partial", "partial", None),
    "nothing_renamed": (_leave(*TREE), "unknown", "not_done", None),
    "third_name": (_third, "unknown", "unknown", None),
    "unselectable": (_unselectable, "unknown", "unknown", None),
    "carried_along": (_when_renaming(lambda b: b.add("Work/new")), "unknown", "unknown", EXTRA),
    "appeared_below_source": (
        _after_renaming(lambda b: b.add("Work/late")),
        "unknown",
        "unknown",
        EXTRA,
    ),
    "look_alike_at_target": (
        _after_renaming(lambda b: b.add("JOB")),
        "unknown",
        "unknown",
        EXTRA,
    ),
}


def test_an_unexpected_name_below_by_another_namespaces_delimiter(
    harness: Harness, mailbox: Box
) -> None:
    mailbox.namespaces = ([("", "/")], [("#other.", ".")], None)
    proposal = _approved(harness, "Work", "Job")
    _after_renaming(lambda b: b.add("Work.late"))(mailbox)
    result = _commit(harness, proposal)
    assert (result.outcome, result.notes) == ("unknown", (EXTRA, "subscriptions_unchanged"))


@pytest.mark.parametrize("says_no", [False, True], ids=["ok", "no"])
@pytest.mark.parametrize("case", _TABLE)
def test_the_outcome_comes_from_list(
    harness: Harness, mailbox: Box, case: str, says_no: bool
) -> None:
    change, after_ok, after_no, note = _TABLE[case]
    proposal = _approved(harness, "Work", "Job")
    change(mailbox)
    mailbox.rename_says_no = says_no

    result = _commit(harness, proposal)

    expected = after_no if says_no else after_ok
    assert result.outcome == expected
    assert (EXTRA in result.notes) == (note == EXTRA)
    if expected == "done":
        assert "subscriptions_unchanged" not in result.notes
    else:
        assert "subscriptions_unchanged" in result.notes
        assert mailbox.writes() == ['RENAME "Work" "Job"']


def test_the_states_of_a_partial_rename(harness: Harness, mailbox: Box) -> None:
    proposal = _approved(harness, "Work", "Job")
    mailbox.rename_leaves = {"Work/a/b"}
    assert _states(_commit(harness, proposal)) == ["renamed", "renamed", "not_renamed"]


def test_both_names_listed_is_unknown(harness: Harness, mailbox: Box) -> None:
    proposal = _approved(harness, "P", "Job")
    _after_renaming(lambda b: b.add("P"))(mailbox)
    result = _commit(harness, proposal)
    assert (result.outcome, _states(result)) == ("unknown", ["unknown"])


@pytest.mark.parametrize("says_no", [False, True], ids=["ok", "no"])
def test_a_source_kept_unselectable_is_unknown(
    harness: Harness, mailbox: Box, says_no: bool
) -> None:
    proposal = _approved(harness, "P", "Job")
    mailbox.rename_leaves = {"P"}
    mailbox.rename_says_no = says_no
    _after_renaming(lambda b: setattr(b.folders["P"], "attributes", ("\\Noselect",)))(mailbox)
    result = _commit(harness, proposal)
    assert (result.outcome, _states(result)) == ("unknown", ["unknown"])


def test_a_rename_the_guard_refuses_is_not_read_back(
    w: SimpleNamespace, harness: Harness, mailbox: Box, monkeypatch: pytest.MonkeyPatch
) -> None:
    proposal = _approved(harness, "Work", "Job")
    refused: list[str] = []

    def send(self: Any, step: Any) -> Any:
        refused.append(step.verb.value)
        raise w.grammar.WriteRefused("out_of_scope")

    monkeypatch.setattr(w.session.WriteSession, "send", send)
    result = harness.engine.commit(proposal).outcome
    assert refused == ["RENAME"]
    assert (result.outcome, _states(result)) == ("not_done", ["not_renamed"] * 3)
    assert result.notes == ("subscriptions_unchanged", "command_not_sent")
    assert mailbox.writes() == []
    # The recheck ends with NAMESPACE: a read-back would add a LIST behind it.
    verbs = [line.split(" ", 1)[0] for line in _last_connection(mailbox)]
    assert "LIST" in verbs
    assert "LIST" not in verbs[verbs.index("NAMESPACE") :]


def test_a_dropped_rename_is_not_read_back(harness: Harness, mailbox: Box) -> None:
    proposal = _approved(harness, "Work", "Job")
    mailbox.fail("RENAME", "drop_during")
    result = _commit(harness, proposal)
    assert (result.outcome, result.notes) == ("unknown", ("subscriptions_unchanged",))


def test_a_parent_the_server_creates_again(harness: Harness, mailbox: Box) -> None:
    proposal = _approved(harness, "Work2", new_parent="P")
    _when_renaming(lambda b: _drop(b, "P"))(mailbox)
    assert _commit(harness, proposal).outcome == "done"
    assert "P" in mailbox.folders


def test_a_look_alike_the_recheck_showed_leaves_the_rename_done(
    harness: Harness, mailbox: Box
) -> None:
    mailbox.add("work")
    assert _commit(harness, _approved(harness, "Work", "Job")).outcome == "done"


def test_a_failed_read_back_is_unknown(harness: Harness, mailbox: Box) -> None:
    proposal = _approved(harness, "Work", "Job")
    mailbox.fail("LIST", "no", after=2)
    result = _commit(harness, proposal)
    assert (result.outcome, _states(result)) == ("unknown", ["unknown"] * 3)
    assert result.notes == ("read_back_failed", "subscriptions_unchanged")
    assert mailbox.writes() == ['RENAME "Work" "Job"']


def test_a_failed_read_back_after_a_no_is_unknown(harness: Harness, mailbox: Box) -> None:
    proposal = _approved(harness, "Work", "Job")
    mailbox.rename_says_no = True
    mailbox.fail("LIST", "no", after=2)
    result = _commit(harness, proposal)
    assert result.outcome == "unknown"
    assert "read_back_failed" in result.notes
    assert mailbox.writes() == ['RENAME "Work" "Job"']


def test_a_server_that_moves_the_subscriptions_itself(harness: Harness, mailbox: Box) -> None:
    mailbox.subscriptions = "moved"
    result = _commit(harness, _approved(harness, "Work", "Job"))
    assert (result.outcome, result.notes) == ("done", ())
    assert mailbox.subscribed == {"Job", "Job/a", "Work2"}
    assert len(mailbox.writes()) == 5


def test_a_nested_folder_moves_to_another_parent(harness: Harness, mailbox: Box) -> None:
    result = _commit(harness, _approved(harness, "Work/a", new_parent="P"))
    assert mailbox.writes() == [
        'RENAME "Work/a" "P/a"',
        'SUBSCRIBE "P/a"',
        'UNSUBSCRIBE "Work/a"',
    ]
    assert (result.outcome, _states(result)) == ("done", ["renamed"] * 2)
    assert {"P/a", "P/a/b"} <= set(mailbox.folders)


def test_a_stalled_rename_times_out_with_a_result(make: Make, mailbox: Box) -> None:
    harness = make(limits=Limits(imap_read_seconds=1))
    proposal = _approved(harness, "Work", "Job")
    mailbox.fail("RENAME", "stall")
    assert _commit(harness, proposal).outcome == "unknown"
    assert mailbox.writes() == ['RENAME "Work" "Job"']


@pytest.mark.parametrize("command", ["STATUS", "LSUB", "LIST", "NAMESPACE"])
def test_a_read_timeout_at_recheck_writes_nothing(make: Make, mailbox: Box, command: str) -> None:
    harness = make(limits=Limits(imap_read_seconds=1))
    proposal = _approved(harness, "Work", "Job")
    mailbox.fail(command, "stall")
    with pytest.raises(Exception):  # noqa: B017 - the connection's own error
        harness.engine.commit(proposal)
    assert mailbox.pending(command) == 0
    assert mailbox.writes() == []
    assert harness.audit_lines()[-1]["outcome"] == "not_done"


def test_apply_does_not_raise_once_renamed(
    w: SimpleNamespace, harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran: list[bool] = []

    def classify(view: Any, old: str, new: str) -> str:
        ran.append(True)
        raise RuntimeError("boom")

    monkeypatch.setattr(w.rename_folder, "_classify", classify)
    result = _commit(harness, _approved(harness, "Work", "Job"))
    assert ran
    assert (result.outcome, result.notes) == (
        "unknown",
        ("read_back_failed", "subscriptions_unchanged"),
    )


@pytest.mark.parametrize(
    ("command", "note"),
    [("SUBSCRIBE", "subscribe_failed"), ("UNSUBSCRIBE", "unsubscribe_failed")],
)
def test_a_refused_subscription_stops_nothing(
    harness: Harness, mailbox: Box, command: str, note: str
) -> None:
    proposal = _approved(harness, "Work", "Job")
    mailbox.fail(command, "no")
    result = _commit(harness, proposal)
    assert (result.outcome, result.notes) == ("done", (note,))
    assert len(mailbox.writes()) == 5
    assert _states(result) == ["renamed"] * 3


def test_a_server_that_refuses_every_subscription_change(harness: Harness, mailbox: Box) -> None:
    mailbox.subscriptions = "refused"
    result = _commit(harness, _approved(harness, "Work", "Job"))
    assert result.notes == ("subscribe_failed", "unsubscribe_failed")
    assert len(mailbox.writes()) == 5


def test_an_unanswered_subscription_is_unknown_and_keeps_the_states(
    harness: Harness, mailbox: Box
) -> None:
    proposal = _approved(harness, "Work", "Job")
    mailbox.fail("SUBSCRIBE", "drop_during")
    result = _commit(harness, proposal)
    assert (result.outcome, _states(result)) == ("unknown", ["renamed"] * 3)
    assert len(mailbox.writes()) == 2


# -- drops, stalls, deadlines and refusals (T-32) --------------------------------------------

# command and how many good ones go before the failed one, in a commit with two subscriptions
_STEPS = [
    ("LOGIN", 0),
    *[("STATUS", n) for n in range(3)],
    ("LSUB", 0),
    *[("LIST", n) for n in range(4)],
    *[("NAMESPACE", n) for n in range(2)],
    ("RENAME", 0),
    *[("SUBSCRIBE", n) for n in range(2)],
    *[("UNSUBSCRIBE", n) for n in range(2)],
    ("LOGOUT", 0),
]
_KINDS = ["no", "bad", "drop_before", "drop_during", "drop_after", "stall", "deadline"]


# The last command of the recheck: a connection that drops behind it shows at the RENAME.
_LAST_RECHECKED = ("NAMESPACE", 0)
# The RENAME, its read-back and the subscription changes.
_FROM_THE_RENAME = [*_STEPS[_STEPS.index(("RENAME", 0)) : -1], ("LIST", 2), ("LIST", 3)]
_FROM_THE_RENAME.append(("NAMESPACE", 1))


@pytest.mark.parametrize("kind", _KINDS)
@pytest.mark.parametrize(("command", "after"), _STEPS)
def test_an_error_code_means_nothing_was_written(
    harness: Harness, mailbox: Box, command: str, after: int, kind: str
) -> None:
    proposal = _approved(harness, "Work", "Job")
    ran: list[bool] = []

    def expire() -> None:
        ran.append(True)
        harness.expire_deadline()

    if kind in ("stall", "deadline"):
        mailbox.before(command, lambda: _on_nth(mailbox, command, after, expire))
    if kind != "deadline":
        mailbox.fail(command, kind, after=after)
    connections = mailbox.server.connections
    try:
        result = harness.engine.commit(proposal).outcome
    except Exception:
        assert mailbox.writes() == []
        assert harness.audit_lines()[-1]["outcome"] == "not_done"
        assert command != "RENAME"
    else:
        if not mailbox.writes():
            assert ((command, after), kind) == (_LAST_RECHECKED, "drop_after")
            assert result.outcome == "unknown"
        else:
            assert mailbox.writes()[0] == 'RENAME "Work" "Job"'
        if command == "RENAME":
            assert result.outcome != "done"
        if kind == "deadline" and (command, after) in _FROM_THE_RENAME:
            assert result.outcome == "unknown"
        # A refusal of a recheck command is an error, never a result.
        if kind in ("no", "bad") and command in ("STATUS", "LSUB"):
            raise AssertionError(result)
    assert mailbox.server.connections == connections + 1
    assert len(mailbox.writes()) == len(set(mailbox.writes()))
    if kind != "deadline":
        assert mailbox.pending(command) == 0
    if kind in ("stall", "deadline"):
        assert ran


def _on_nth(box: Box, command: str, after: int, call: Callable[[], None]) -> None:
    """Call ``call`` on the ``after``-th ``command`` from the one being handled now."""
    if after:
        box.before(command, lambda: _on_nth(box, command, after - 1, call))
    else:
        call()


@pytest.mark.parametrize(
    ("command", "kind", "outcome"),
    [
        ("RENAME", "no", "not_done"),
        ("RENAME", "drop_before", "unknown"),
        ("RENAME", "drop_during", "unknown"),
        ("SUBSCRIBE", "drop_before", "unknown"),
        ("UNSUBSCRIBE", "drop_after", "unknown"),
    ],
)
def test_the_outcome_of_a_failed_write(
    harness: Harness, mailbox: Box, command: str, kind: str, outcome: str
) -> None:
    proposal = _approved(harness, "Work", "Job")
    mailbox.fail(command, kind)
    result = _commit(harness, proposal)
    assert result.outcome == outcome
    assert mailbox.pending(command) == 0
