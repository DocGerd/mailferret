"""``create_folder`` (A§2.5.6): T-25, T-26, T-27, T-32, T-33, L-41, L-100."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mailferret.limits import MAX_CREATE_FOLDER_LEVELS, MAX_FOLDER_NAME_BYTES, Limits
from tests.support.write_boxes import CAPABILITIES, Box, Harness

FAILURES = ["no", "bad", "drop_before", "drop_during", "drop_after", "stall"]


@pytest.fixture
def make(w: SimpleNamespace, box: Box, tmp_path: Path) -> Callable[..., Harness]:
    """The real operation."""

    def factory(on: Box | None = None, **kwargs: Any) -> Harness:
        return Harness(w, on or box, tmp_path, **kwargs)

    return factory


@pytest.fixture
def harness(make: Callable[..., Harness]) -> Harness:
    return make()


def _request(harness: Harness, path: tuple[str, ...], parents: bool = False) -> Any:
    return harness.w.create_folder.CreateRequest(path, parents)


def _propose(harness: Harness, *path: str, parents: bool = False) -> Any:
    return harness.propose("create_folder", _request(harness, path, parents))


def _approved(harness: Harness, *path: str, parents: bool = False) -> str:
    return harness.approved("create_folder", _request(harness, path, parents))


def _commit(harness: Harness, *path: str, parents: bool = False) -> Any:
    before = harness.box.server.connections
    result = harness.engine.commit(_approved(harness, *path, parents=parents)).outcome
    assert harness.box.server.connections == before + 2
    writes = harness.box.writes()
    assert len(writes) == len(set(writes))
    return result


def _error(harness: Harness, call: Callable[[], Any], code: str, limit: str | None = None) -> str:
    with pytest.raises(harness.w.api.WriteError) as caught:
        call()
    assert (caught.value.code, caught.value.limit) == (code, limit), str(caught.value)
    assert harness.box.writes() == []
    return str(caught.value)


def _refused(harness: Harness, *path: str, parents: bool = True, code: str = "refused") -> str:
    return _error(harness, lambda: _propose(harness, *path, parents=parents), code)


def _states(outcome: Any) -> list[tuple[str, str]]:
    return [(folder.name, folder.state) for folder in outcome.folders]


# -- the plan --------------------------------------------------------------------------------


def test_one_level_is_created_and_subscribed(harness: Harness, box: Box) -> None:
    proposed = _propose(harness, "New")
    assert [(f.role, f.name) for f in proposed.folders] == [("create", "New")]
    assert (proposed.count, proposed.method, proposed.facts, proposed.notes) == (1, None, {}, ())
    assert box.writes() == []

    result = _commit(harness, "New")

    assert box.writes() == ['CREATE "New"', 'SUBSCRIBE "New"']
    assert (result.outcome, result.notes) == ("done", ())
    assert _states(result) == [("New", "created")]
    assert "New" in box.subscribed


def test_missing_levels_are_created_top_down(harness: Harness, box: Box) -> None:
    result = _commit(harness, "Old", "a", "b", parents=True)
    assert box.writes() == [
        'CREATE "Old/a"',
        'SUBSCRIBE "Old/a"',
        'CREATE "Old/a/b"',
        'SUBSCRIBE "Old/a/b"',
    ]
    assert result.outcome == "done"
    assert _states(result) == [("Old/a", "created"), ("Old/a/b", "created")]


def test_a_missing_parent_needs_create_parents(harness: Harness) -> None:
    message = _refused(harness, "a", "b", parents=False)
    assert "create_parents" in message
    assert _propose(harness, "Old", "b").count == 1


@pytest.mark.parametrize("path", [("Old",), ("INBOX",), ("Archive",)])
def test_an_existing_folder_is_refused(harness: Harness, path: tuple[str, ...]) -> None:
    assert "exists" in _refused(harness, *path)


@pytest.mark.parametrize(
    ("listed", "path"),
    [
        ("Work", ("work",)),
        ("Work", ("WORK", "a")),
        ("Wo\u200brk", ("Work",)),
        ("Wo\u200brk", ("Work", "a")),
        ("Cafe\u0301", ("Caf\u00e9",)),
        ("Star\u2605\ufe0f", ("Star\u2605",)),
        ("INBOX", ("inbox",)),
        ("INBOX", ("Inbox", "a")),
    ],
)
def test_a_look_alike_is_refused(
    harness: Harness, box: Box, listed: str, path: tuple[str, ...]
) -> None:
    if listed != "INBOX":
        box.add(listed)
    assert "look-alike" in _refused(harness, *path)


@pytest.mark.parametrize("parents", [True, False])
def test_a_look_alike_parent_is_named_with_and_without_the_option(
    harness: Harness, box: Box, parents: bool
) -> None:
    box.add("Wo\u200brk")
    assert "look-alike" in _refused(harness, "Work", "a", parents=parents)


def test_an_inbox_variant_is_refused_when_inbox_is_not_listed(harness: Harness, box: Box) -> None:
    del box.folders["INBOX"]
    assert "look-alike" in _refused(harness, "Inbox")


@pytest.mark.parametrize("path", [("A",), ("A", "B"), ("A", "C"), ("A", "B", "C"), ("a",)])
def test_a_folder_listed_below_an_unlisted_level_refuses(
    harness: Harness, box: Box, path: tuple[str, ...]
) -> None:
    box.add("A/B")
    assert "below" in _refused(harness, *path)


@pytest.mark.parametrize(
    "level",
    [
        "",
        " a",
        "a ",
        "\u3000a",
        'a"b',
        "a\\b",
        "a*",
        "a%",
        "a\r\nb",
        "a\tb",
        "a\x00",
        "a\x7f",
        "a\x85b",
        "\x1b[2J",
        "\x1b]0;x\x07",
        "\x9b1m",
        "a\u2028b",
        "a\u2029b",
        "a\u200bb",
        "a\u202eb",
        "a\ud800",
        "e\u0301",
        "a\u3164",
        ".",
        "..",
        "~",
        "~a",
    ],
)
@pytest.mark.parametrize("first", [True, False])
def test_a_level_on_the_refusal_list(harness: Harness, level: str, first: bool) -> None:
    path = (level,) if first else ("Old", level)
    _refused(harness, *path, code="invalid_input")
    assert not any(line.startswith("LIST") for line in harness.box.commands())


def test_an_empty_path_and_a_leading_hash(harness: Harness) -> None:
    _refused(harness, code="invalid_input")
    _refused(harness, "#news", code="invalid_input")
    assert _propose(harness, "Old", "#news").count == 1


@pytest.mark.parametrize("level", ["a&b", "x {3}", "{3}", "a#", "a~", "...", "a.b", "B\u00fcro"])
def test_an_allowed_name_goes_out_quoted_and_encoded(
    harness: Harness, box: Box, level: str
) -> None:
    result = _commit(harness, level)
    wire = {"a&b": "a&-b", "B\u00fcro": "B&APw-ro"}.get(level, level)
    assert box.writes() == [f'CREATE "{wire}"', f'SUBSCRIBE "{wire}"']
    assert result.outcome == "done"
    assert level in box.folders


@pytest.mark.parametrize("path", [("a/b",), ("Old", "a/b")])
def test_the_list_delimiter_in_a_level(harness: Harness, path: tuple[str, ...]) -> None:
    harness.box.namespaces = (None, None, None)
    _refused(harness, *path, code="invalid_input")


def test_a_namespace_delimiter_in_a_level(harness: Harness) -> None:
    harness.box.namespaces = ([("", "/")], [("#other.", ".")], None)
    _refused(harness, "a.b", code="invalid_input")


def test_without_a_list_delimiter(make: Callable[..., Harness], make_box: Any) -> None:
    box = make_box()
    box.folders["INBOX"].delimiter = None
    box.namespaces = ([("", "/")], None, None)
    harness = make(box)
    _refused(harness, "Work/a", code="invalid_input")
    assert "hierarchy" in _refused(harness, "Work", "a")
    assert _commit(harness, "Work").outcome == "done"
    assert box.writes()[0] == 'CREATE "Work"'


# -- the personal namespace ------------------------------------------------------------------


def _prefixed(make_box: Any) -> Box:
    box: Box = make_box(delimiter=".")
    box.namespaces = ([("INBOX.", ".")], None, [("", ".")])
    return box


@pytest.mark.parametrize("path", [("a", "b"), ("INBOX", "a", "b")])
def test_the_personal_prefix_is_not_a_level(
    make: Callable[..., Harness], make_box: Any, path: tuple[str, ...]
) -> None:
    box = _prefixed(make_box)
    result = _commit(make(box), *path, parents=True)
    assert result.outcome == "done"
    assert _states(result) == [("INBOX.a", "created"), ("INBOX.a.b", "created")]
    assert [line for line in box.writes() if line.startswith("CREATE")] == [
        'CREATE "INBOX.a"',
        'CREATE "INBOX.a.b"',
    ]


@pytest.mark.parametrize("path", [("inbox", "a"), ("INBOX",), ("Inbox",)])
def test_a_look_alike_of_the_prefix_is_refused(
    make: Callable[..., Harness], make_box: Any, path: tuple[str, ...]
) -> None:
    assert "prefix" in _refused(make(_prefixed(make_box)), *path)


def test_the_prefix_folder_must_allow_children(make: Callable[..., Harness], make_box: Any) -> None:
    box = _prefixed(make_box)
    box.folders["INBOX"].attributes = ("\\Noinferiors",)
    assert "below it" in _refused(make(box), "a")


def test_the_prefix_folder_is_checked_without_a_list_delimiter(
    make: Callable[..., Harness], make_box: Any
) -> None:
    box = make_box()
    box.folders["INBOX"].delimiter = None
    box.folders["INBOX"].attributes = ("\\Noinferiors",)
    box.namespaces = ([("INBOX.", ".")], None, None)
    assert "below it" in _refused(make(box), "a")


@pytest.mark.parametrize("parents", [True, False])
@pytest.mark.parametrize("above", [None, "u"])
def test_an_unlisted_prefix_folder_is_refused(
    harness: Harness, box: Box, above: str | None, parents: bool
) -> None:
    box.namespaces = ([("u/me/", "/")], None, None)
    if above:
        box.add(above, "\\Noinferiors")
    assert "namespace's folder" in _refused(harness, "a", parents=parents)


def test_inbox_as_the_prefix_folder_may_be_spelled_in_any_case(
    make: Callable[..., Harness], make_box: Any
) -> None:
    box = make_box(delimiter=".")
    box.namespaces = ([("inbox.", ".")], None, None)
    assert _propose(make(box), "a").count == 1
    box.folders["INBOX"].attributes = ("\\Noinferiors",)
    assert "below it" in _refused(make(box), "a")


def test_a_prefix_that_does_not_end_at_a_level(harness: Harness) -> None:
    harness.box.namespaces = ([("mine", "/")], None, None)
    assert "level" in _refused(harness, "a")


def test_no_personal_namespace(harness: Harness) -> None:
    harness.box.namespaces = (None, [("Other/", "/")], None)
    assert "personal namespace" in _refused(harness, "a")


@pytest.mark.parametrize(
    "path", [("Shared", "x"), ("shared", "x"), ("Shared",), ("Other", "u", "x")]
)
def test_a_shared_root_that_list_does_not_show(harness: Harness, path: tuple[str, ...]) -> None:
    harness.box.namespaces = ([("", "/")], [("Other/", "/")], [("Shared/", "/")])
    assert "personal namespace" in _refused(harness, *path)


def test_a_protected_name_that_no_folder_has(make: Callable[..., Harness]) -> None:
    harness = make(protected_folders=("Secret",))
    assert "protected" in _refused(harness, "Secret")
    assert "protected" in _refused(harness, "Secret", "a")


@pytest.mark.parametrize(
    ("attributes", "rule"),
    [
        (("\\Noinferiors",), "below it"),
        (("\\Noselect",), "selected"),
        (("\\NonExistent",), "selected"),
        (("\\All",), "virtual"),
        (("\\Trash",), "Trash"),
    ],
)
def test_the_parent_must_allow_a_child(
    harness: Harness, box: Box, attributes: tuple[str, ...], rule: str
) -> None:
    box.add("P", *attributes)
    assert rule in _refused(harness, "P", "a")


@pytest.mark.parametrize("namespace", [True, False], ids=["namespace", "list-only"])
@pytest.mark.parametrize("first", ["Bin", "BIN"])
def test_nothing_below_the_configured_trash_that_is_not_listed(
    make: Callable[..., Harness], box: Box, first: str, namespace: bool
) -> None:
    if not namespace:
        box.server.capabilities.remove("NAMESPACE")
    assert "below the Trash" in _refused(make(trash_folder="Bin"), first, "x")


@pytest.mark.parametrize(
    ("configured", "attributes"), [("Bin", ()), (None, ("\\Trash",))], ids=["config", "server"]
)
def test_nothing_deeper_below_a_listed_trash(
    make: Callable[..., Harness], box: Box, configured: str | None, attributes: tuple[str, ...]
) -> None:
    box.add("Bin", *attributes)
    box.add("Bin/x")
    harness = make(trash_folder=configured)
    assert "below the Trash" in _refused(harness, "Bin", "x", "y", parents=False)


@pytest.mark.parametrize("listed", [True, False], ids=["delimiter", "no-list-delimiter"])
def test_a_trash_folder_above_the_prefix_folder(
    make: Callable[..., Harness], make_box: Any, listed: bool
) -> None:
    box = make_box(delimiter=".")
    if not listed:
        box.folders["INBOX"].delimiter = None
    box.add("x.me").delimiter = "." if listed else None
    box.namespaces = ([("x.me.", ".")], None, None)
    assert "below the Trash" in _refused(make(box, trash_folder="x"), "a")


# -- limits ----------------------------------------------------------------------------------


def test_one_level_over_l100_below_existing_parents(harness: Harness, box: Box) -> None:
    levels = [f"d{n}" for n in range(MAX_CREATE_FOLDER_LEVELS + 1)]
    for n in range(1, MAX_CREATE_FOLDER_LEVELS + 1):
        box.add("/".join(levels[:n]))
    _error(harness, lambda: _propose(harness, *levels), "limit_exceeded", "L-100")


def test_l100_levels_are_created(harness: Harness, box: Box) -> None:
    levels = [f"d{n}" for n in range(MAX_CREATE_FOLDER_LEVELS)]
    result = _commit(harness, *levels, parents=True)
    assert result.outcome == "done"
    assert len(result.folders) == MAX_CREATE_FOLDER_LEVELS


def test_a_level_over_l41_needs_no_server(harness: Harness) -> None:
    _error(
        harness,
        lambda: _propose(harness, "a" * (MAX_FOLDER_NAME_BYTES + 1)),
        "limit_exceeded",
        "L-41",
    )
    assert not any(line.startswith("LIST") for line in harness.box.commands())


@pytest.mark.parametrize(
    "path",
    [
        ("a" * (MAX_FOLDER_NAME_BYTES // 2), "b" * (MAX_FOLDER_NAME_BYTES // 2)),
        # Within the limit as UTF-8, over it as modified UTF-7.
        ("\u00fc" * (MAX_FOLDER_NAME_BYTES // 2),),
    ],
)
def test_a_full_name_over_l41(harness: Harness, path: tuple[str, ...]) -> None:
    _error(harness, lambda: _propose(harness, *path, parents=True), "limit_exceeded", "L-41")


@pytest.mark.parametrize("below", [None, "/x/y", "/X"], ids=["plain", "listed-below", "alike"])
def test_a_long_server_prefix_is_refused_before_any_scan(
    w: SimpleNamespace,
    harness: Harness,
    box: Box,
    monkeypatch: pytest.MonkeyPatch,
    below: str | None,
) -> None:
    prefix = "a/" * (MAX_FOLDER_NAME_BYTES // 2)
    box.add(prefix.removesuffix("/"))
    if below:
        box.add(prefix.removesuffix("/") + below)
    box.namespaces = ([(prefix, "/")], None, None)

    def below_trash(view: Any, name: str) -> bool:
        raise AssertionError("scanned")

    def check_new(view: Any, name: str) -> None:
        raise AssertionError("scanned")

    monkeypatch.setattr(w.create_folder, "_below_trash", below_trash)
    monkeypatch.setattr(w.folders.FolderView, "check_new", check_new)
    _error(harness, lambda: _propose(harness, "x"), "limit_exceeded", "L-41")


def test_a_full_name_at_l41_is_created(harness: Harness, box: Box) -> None:
    root = "p" * (MAX_FOLDER_NAME_BYTES - 2)
    box.add(root)
    box.namespaces = ([(root + "/", "/")], None, None)
    result = _commit(harness, "x")
    assert result.outcome == "done"
    assert _states(result) == [(root + "/x", "created")]


# -- T-25, T-27 ------------------------------------------------------------------------------


def test_without_a_decision_nothing_is_created(harness: Harness, box: Box) -> None:
    proposal = _propose(harness, "New").proposal_id
    _error(harness, lambda: harness.engine.commit(proposal), "approval_required")
    assert "New" not in box.folders


def _after_approval(harness: Harness, change: Callable[[], Any], *path: str) -> str:
    proposal = _approved(harness, *path, parents=True)
    change()
    connections = harness.box.server.connections
    with pytest.raises(harness.w.api.WriteError) as caught:
        harness.engine.commit(proposal)
    assert harness.box.server.connections == connections + 1
    assert harness.box.writes() == []
    return caught.value.code


@pytest.mark.parametrize(
    ("path", "appears"),
    [(("New",), "New"), (("a", "b"), "a"), (("a", "b"), "a/b"), (("Old", "a"), "Old/a")],
)
def test_a_level_that_appeared_is_state_changed(
    harness: Harness, box: Box, path: tuple[str, ...], appears: str
) -> None:
    assert _after_approval(harness, lambda: box.add(appears), *path) == "state_changed"


@pytest.mark.parametrize("gone", ["p", "p/q"])
def test_a_parent_that_went_is_state_changed(harness: Harness, box: Box, gone: str) -> None:
    box.add("p")
    box.add("p/q")
    change = lambda: box.folders.pop(gone)  # noqa: E731
    assert _after_approval(harness, change, "p", "q", "a") == "state_changed"


def test_a_prefix_folder_that_went_is_state_changed(harness: Harness, box: Box) -> None:
    box.namespaces = ([("pub/", "/")], None, None)
    box.add("pub")
    change = lambda: box.folders.pop("pub")  # noqa: E731
    assert _after_approval(harness, change, "a") == "state_changed"


def test_a_prefix_folder_that_went_from_above_the_parent(harness: Harness, box: Box) -> None:
    box.namespaces = ([("pub/", "/")], None, None)
    box.add("pub")
    box.add("pub/q")
    change = lambda: box.folders.pop("pub")  # noqa: E731
    assert _after_approval(harness, change, "q", "a") == "refused"


@pytest.mark.parametrize("path", [("x",), ("Me", "x")])
def test_a_changed_prefix_is_state_changed(
    harness: Harness, box: Box, path: tuple[str, ...]
) -> None:
    box.add("Me")

    def change() -> None:
        box.namespaces = ([("Me/", "/")], None, None)

    assert _after_approval(harness, change, *path) == "state_changed"


@pytest.mark.parametrize("path", [("a.b",), ("a", "b")])
def test_a_changed_delimiter_is_state_changed(
    harness: Harness, box: Box, path: tuple[str, ...]
) -> None:
    def change() -> None:
        for folder in box.folders.values():
            folder.delimiter = "."
        box.namespaces = ([("", ".")], None, None)

    assert _after_approval(harness, change, *path) == "state_changed"


def test_a_parent_that_now_refuses_children(harness: Harness, box: Box) -> None:
    def change() -> None:
        box.folders["Old"].attributes = ("\\Noinferiors",)

    assert _after_approval(harness, change, "Old", "a") == "refused"


@pytest.mark.parametrize("appears", ["new", "New/child"])
def test_a_rule_broken_since_the_proposal(harness: Harness, box: Box, appears: str) -> None:
    assert _after_approval(harness, lambda: box.add(appears), "New") == "refused"


@pytest.mark.parametrize("command", ["LIST", "NAMESPACE"])
@pytest.mark.parametrize("failure", ["no", "drop_before", "drop_during", "stall"])
def test_a_failed_recheck_writes_nothing(
    harness: Harness, box: Box, command: str, failure: str
) -> None:
    proposal = _approved(harness, "New")
    if failure == "stall":
        box.before(command, harness.expire_deadline)
    box.fail(command, failure)
    with pytest.raises(Exception) as caught:
        harness.engine.commit(proposal)
    code = getattr(caught.value, "code", None)
    if failure == "no":
        assert code == "refused"
    if failure == "stall":
        assert code == "timeout"
    assert box.pending(command) == 0
    assert box.writes() == []
    assert harness.audit_lines()[-1]["outcome"] == "not_done"


@pytest.mark.parametrize("command", ["LIST", "NAMESPACE"])
def test_a_read_timeout_at_recheck_writes_nothing(
    make: Callable[..., Harness], box: Box, command: str
) -> None:
    harness = make(limits=Limits(imap_read_seconds=1))
    proposal = _approved(harness, "New")
    box.fail(command, "stall")
    with pytest.raises(Exception):  # noqa: B017 - the connection's own error
        harness.engine.commit(proposal)
    assert box.pending(command) == 0
    assert box.writes() == []
    assert harness.audit_lines()[-1]["outcome"] == "not_done"


def test_a_folder_that_appears_after_the_recheck_listed(harness: Harness, box: Box) -> None:
    proposal = _approved(harness, "New")
    box.before("NAMESPACE", lambda: box.add("New"))
    result = harness.engine.commit(proposal).outcome
    assert (result.outcome, _states(result)) == ("not_done", [("New", "not_created")])
    assert box.writes() == ['CREATE "New"']


# -- special use (#214) ----------------------------------------------------------------------

USE_CAPABILITIES = (*CAPABILITIES, "CREATE-SPECIAL-USE")


@pytest.fixture
def use_box(make_box: Any) -> Box:
    made: Box = make_box(capabilities=USE_CAPABILITIES)
    return made


@pytest.fixture
def using(make: Callable[..., Harness], use_box: Box) -> Harness:
    return make(use_box)


def _use_request(harness: Harness, *path: str, use: str = "archive") -> Any:
    return harness.w.create_folder.CreateRequest(path, True, use)


def _use_propose(harness: Harness, *path: str, use: str = "archive") -> Any:
    return harness.propose("create_folder", _use_request(harness, *path, use=use))


def _use_approved(harness: Harness, *path: str, use: str = "archive") -> str:
    return harness.approved("create_folder", _use_request(harness, *path, use=use))


@pytest.mark.parametrize(
    ("use", "attribute"), [("archive", "Archive"), ("drafts", "Drafts"), ("sent", "Sent")]
)
def test_a_special_use_goes_on_the_last_level(
    using: Harness, use_box: Box, use: str, attribute: str
) -> None:
    proposed = _use_propose(using, "a", "b", use=use)
    assert [(f.name, f.special_use) for f in proposed.folders] == [("a", None), ("a/b", use)]
    stored = using.store.read_proposal(proposed.proposal_id)
    assert stored is not None
    assert stored.proposal.targets["folders"] == [
        {"role": "create", "name": "a"},
        {"role": "create", "name": "a/b", "special_use": use},
    ]
    using.decide(proposed.proposal_id)

    result = using.engine.commit(proposed.proposal_id).outcome

    assert use_box.writes() == [
        'CREATE "a"',
        'SUBSCRIBE "a"',
        f'CREATE "a/b" (USE (\\{attribute}))',
        'SUBSCRIBE "a/b"',
    ]
    assert (result.outcome, result.notes) == ("done", ())
    assert {line["special_use"] for line in using.audit_lines()} == {use}


def test_without_a_special_use_nothing_names_one(using: Harness) -> None:
    proposed = _propose(using, "a")
    stored = using.store.read_proposal(proposed.proposal_id)
    assert stored is not None
    assert stored.proposal.targets["folders"] == [{"role": "create", "name": "a"}]
    using.decide(proposed.proposal_id)
    using.engine.commit(proposed.proposal_id)
    assert not any("special_use" in line for line in using.audit_lines())


@pytest.mark.parametrize("use", ["trash", "junk", "all", "flagged", "important", "Sent", ""])
def test_another_special_use_is_rejected(using: Harness, use: str) -> None:
    _error(using, lambda: _use_propose(using, "a", use=use), "invalid_input")


@pytest.mark.parametrize("missing", ["CREATE-SPECIAL-USE", "SPECIAL-USE"])
def test_a_missing_capability_refuses_the_proposal(
    using: Harness, use_box: Box, missing: str
) -> None:
    use_box.server.capabilities.remove(missing)
    message = _error(using, lambda: _use_propose(using, "a"), "refused")
    assert message == "the server cannot set a special use"
    assert not any(line.startswith("LIST") for line in use_box.commands())


@pytest.mark.parametrize("missing", ["CREATE-SPECIAL-USE", "SPECIAL-USE"])
def test_a_capability_gone_at_commit_is_state_changed(
    using: Harness, use_box: Box, missing: str
) -> None:
    proposal = _use_approved(using, "a")
    use_box.server.capabilities.remove(missing)
    _error(using, lambda: using.engine.commit(proposal), "state_changed")


@pytest.mark.parametrize("listed", ["plain", "special"])
def test_an_existing_holder_refuses(using: Harness, use_box: Box, listed: str) -> None:
    setattr(use_box.add("Kept"), listed, ("\\Archive",))
    message = _error(using, lambda: _use_propose(using, "a"), "refused")
    assert message == "a folder with this special use exists"
    assert _use_propose(using, "a", use="sent")


@pytest.mark.parametrize("listed", ["plain", "special"])
def test_a_holder_that_appears_refuses_the_commit(
    using: Harness, use_box: Box, listed: str
) -> None:
    proposal = _use_approved(using, "a")
    setattr(use_box.add("Kept"), listed, ("\\Archive",))
    _error(using, lambda: using.engine.commit(proposal), "refused")


@pytest.mark.parametrize("leaf", ["Bin", "bin"])
def test_the_configured_trash_gets_no_special_use(
    make: Callable[..., Harness], use_box: Box, leaf: str
) -> None:
    harness = make(use_box, trash_folder="Bin")
    message = _error(harness, lambda: _use_propose(harness, leaf), "refused")
    assert message == "the configured Trash folder gets no special use"
    assert _propose(harness, leaf)


@pytest.mark.parametrize("parents", [(), ("p",)])
def test_a_refused_use_is_never_retried_as_a_plain_create(
    using: Harness, use_box: Box, parents: tuple[str, ...]
) -> None:
    proposal = _use_approved(using, *parents, "a")
    use_box.fail("CREATE", "no", code="USEATTR", after=len(parents))

    result = using.engine.commit(proposal).outcome

    leaf = "/".join((*parents, "a"))
    assert [line for line in use_box.writes() if f'"{leaf}"' in line] == [
        f'CREATE "{leaf}" (USE (\\Archive))'
    ]
    assert result.outcome == ("partial" if parents else "not_done")
    assert result.steps[-1].server_code == "USEATTR"
    assert leaf not in use_box.folders
    assert using.audit_lines()[-1]["steps"][-1] == "create.refused.useattr"


def test_a_use_the_server_does_not_list_is_unknown(using: Harness, use_box: Box) -> None:
    use_box.ignore_use = True
    result = using.engine.commit(_use_approved(using, "a")).outcome
    assert (result.outcome, result.notes) == ("unknown", ("special_use_not_listed",))
    assert _states(result) == [("a", "created")]
    assert using.audit_lines()[-1]["outcome"] == "unknown"


@pytest.mark.parametrize("failure", ["drop_before", "drop_during"])
def test_a_drop_during_the_special_use_create_is_unknown(
    using: Harness, use_box: Box, failure: str
) -> None:
    proposal = _use_approved(using, "a")
    use_box.fail("CREATE", failure)
    result = using.engine.commit(proposal).outcome
    assert (result.outcome, _states(result)) == ("unknown", [("a", "unknown")])
    assert use_box.writes() == ['CREATE "a" (USE (\\Archive))']


# -- T-32 ------------------------------------------------------------------------------------

_A = [("a", "created"), ("a/b", "not_created")]
_BOTH = [("a", "created"), ("a/b", "created")]
_LOST = [("a", "created"), ("a/b", "unknown")]


def _expected(command: str, failure: str) -> tuple[str, list[tuple[str, str]]]:
    """For a failure at the second level."""
    refused = failure in ("no", "bad")
    if command == "CREATE":
        if refused:
            return "partial", _A
        # Answered, then dropped: the SUBSCRIBE is the unanswered one.
        return "unknown", _BOTH if failure == "drop_after" else _LOST
    return ("done" if refused else "unknown"), _BOTH


@pytest.mark.parametrize("failure", FAILURES)
@pytest.mark.parametrize("command", ["CREATE", "SUBSCRIBE"])
def test_a_failure_at_the_second_level(
    harness: Harness, box: Box, command: str, failure: str
) -> None:
    if failure == "stall":
        box.before("SUBSCRIBE", lambda: box.before(command, harness.expire_deadline))
    box.fail(command, failure, after=1)

    result = _commit(harness, "a", "b", parents=True)

    outcome, states = _expected(command, failure)
    assert box.pending(command) == 0
    assert (result.outcome, _states(result)) == (outcome, states)
    assert "apply_failed" not in result.notes
    refused = command == "SUBSCRIBE" and failure in ("no", "bad")
    assert ("subscribe_failed" in result.notes) == refused
    assert harness.audit_lines()[-1]["outcome"] == outcome


@pytest.mark.parametrize("failure", FAILURES)
@pytest.mark.parametrize("command", ["CREATE", "SUBSCRIBE"])
def test_a_failure_at_the_first_level(
    harness: Harness, box: Box, command: str, failure: str
) -> None:
    if failure == "stall":
        box.before(command, harness.expire_deadline)
    box.fail(command, failure)

    result = _commit(harness, "a", "b", parents=True)

    assert box.pending(command) == 0
    assert "apply_failed" not in result.notes
    sent = [line.split(" ")[0] for line in box.writes()]
    if failure in ("no", "bad") and command == "CREATE":
        assert result.outcome == "not_done"
        assert sent == ["CREATE"]
        assert {state for _, state in _states(result)} == {"not_created"}
    elif failure in ("no", "bad"):
        assert result.outcome == "done"
        assert sent == ["CREATE", "SUBSCRIBE"] * 2
        assert result.notes == ("subscribe_failed",)
    else:
        assert result.outcome == "unknown"
        assert sent in (["CREATE"], ["CREATE", "SUBSCRIBE"], ["CREATE", "SUBSCRIBE", "CREATE"])
        assert dict(_states(result))["a/b"] != "created"


@pytest.mark.parametrize("command", ["CREATE", "SUBSCRIBE"])
def test_a_read_timeout(make: Callable[..., Harness], box: Box, command: str) -> None:
    harness = make(limits=Limits(imap_read_seconds=1))
    box.fail(command, "stall")
    result = _commit(harness, "New")
    assert result.outcome == "unknown"
    assert [step.status for step in result.steps][-1] == "unknown"


@pytest.mark.parametrize("command", ["LIST", "NAMESPACE"])
@pytest.mark.parametrize("failure", ["no", "drop_before", "drop_during", "stall"])
def test_a_failed_read_back_is_unknown(
    harness: Harness, box: Box, command: str, failure: str
) -> None:
    def arm() -> None:
        box.fail(command, failure)
        if failure == "stall":
            box.before(command, harness.expire_deadline)

    box.before("CREATE", arm)

    result = _commit(harness, "New")

    assert box.pending(command) == 0
    assert (result.outcome, result.notes) == ("unknown", ("read_back_failed",))
    assert _states(result) == [("New", "created")]


def test_no_read_back_on_a_lost_session(harness: Harness, box: Box) -> None:
    box.fail("SUBSCRIBE", "drop_during")
    result = _commit(harness, "New")
    assert (result.outcome, result.notes) == ("unknown", ())
    assert box.commands()[-1].startswith("SUBSCRIBE")


def test_a_folder_the_read_back_does_not_show(harness: Harness, box: Box) -> None:
    box.before("SUBSCRIBE", lambda: box.folders.pop("New"))
    result = _commit(harness, "New")
    assert (result.outcome, result.notes) == ("unknown", ("not_listed",))
    assert _states(result) == [("New", "unknown")]
