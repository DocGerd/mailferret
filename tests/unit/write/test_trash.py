"""``trash``: which folder is the target, and that only ``trash`` reaches it (T-26, T-27, T-32,
T-33). The moving itself is ``test_move``'s."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mailferret.limits import Limits
from tests.support.write_boxes import Box, Harness, quoted


@pytest.fixture
def harness(w: SimpleNamespace, box: Box, tmp_path: Path) -> Harness:
    made = Harness(w, box, tmp_path)
    assert made.operations["trash"] is w.trash.OPERATION
    return made


def _request(harness: Harness, source: str = "INBOX", target: str | None = None) -> Any:
    validity = harness.box.folders[source].uidvalidity
    return harness.w.move.MoveRequest(source, validity, (1, 2), target)


def _error(harness: Harness, call: Callable[[], Any], code: str = "refused") -> str:
    with pytest.raises(harness.w.api.WriteError) as err:
        call()
    assert err.value.code == code, err.value
    assert harness.box.writes() == []
    return str(err.value)


def _not_proposed(harness: Harness, code: str = "refused", source: str = "INBOX") -> str:
    request = _request(harness, source)
    text = _error(harness, lambda: harness.propose("trash", request), code)
    assert harness.files() == []
    return text


def _mark(box: Box, name: str, *special: str) -> None:
    box.folders[name].special = special


@pytest.mark.parametrize(
    ("configured", "target", "found_by"),
    [(None, "Trash", "server"), ("Old", "Old", "config"), ("Trash", "Trash", "config")],
)
def test_the_target_and_how_it_was_found(
    w: SimpleNamespace,
    box: Box,
    tmp_path: Path,
    configured: str | None,
    target: str,
    found_by: str,
) -> None:
    harness = Harness(w, box, tmp_path, trash_folder=configured)
    proposed = harness.propose("trash", _request(harness))
    assert (proposed.operation, proposed.facts) == ("trash", {"found_by": found_by})
    assert [(f.role, f.name) for f in proposed.folders] == [
        ("source", "INBOX"),
        ("target", target),
    ]
    harness.decide(proposed.proposal_id)
    assert harness.engine.commit(proposed.proposal_id).outcome.outcome == "done"
    assert box.writes() == [f'UID MOVE 1,2 "{target}"']


def test_a_target_in_the_request_is_not_read(harness: Harness) -> None:
    proposed = harness.propose("trash", _request(harness, target="Archive"))
    assert [f.name for f in proposed.folders] == ["INBOX", "Trash"]


@pytest.mark.parametrize("marked", [(), ("Trash", "Old")], ids=["none", "several"])
def test_without_one_trash_folder_the_config_key_is_named(
    harness: Harness, box: Box, marked: tuple[str, ...]
) -> None:
    _mark(box, "Trash")
    for name in marked:
        _mark(box, name, "\\Trash")
    assert "trash_folder" in _not_proposed(harness)


def _outside(box: Box) -> None:
    box.namespaces = ([("", "/")], [("Others/", "/")], None)
    _mark(box, "Trash")
    box.add("Others/bin", special=["\\Trash"])


def _shared(box: Box) -> None:
    box.namespaces = ([("", "/")], None, [("Shared/", "/")])
    _mark(box, "Trash")
    box.add("Shared/bin", special=["\\Trash"])


def _unselectable(box: Box) -> None:
    box.folders["Trash"].attributes = ("\\Noselect",)


@pytest.mark.parametrize(
    ("change", "policy", "rule"),
    [
        (None, {"trash_folder": "Nowhere"}, "trash_folder of the config does not exist"),
        (
            lambda box: box.add("Archive/Trash"),
            {"trash_folder": "Archive/Trash", "protected_folders": ("Archive",)},
            "protected",
        ),
        (None, {"protected_folders": ("Trash",)}, "protected"),
        (_outside, {}, "personal namespace"),
        (_shared, {}, "personal namespace"),
        (_unselectable, {}, "cannot be selected"),
    ],
    ids=[
        "missing",
        "configured_protected",
        "marked_protected",
        "other_users",
        "shared",
        "unselectable",
    ],
)
def test_a_trash_folder_that_may_not_be_used(
    w: SimpleNamespace,
    box: Box,
    tmp_path: Path,
    change: Callable[[Box], Any] | None,
    policy: dict[str, Any],
    rule: str,
) -> None:
    if change:
        change(box)
    assert rule in _not_proposed(Harness(w, box, tmp_path, **policy))


@pytest.mark.parametrize(
    ("configured", "source", "code"),
    [
        ("Old", "Trash", "refused"),
        # The source is the resolved target: move's own answer comes first.
        ("Old", "Old", "invalid_input"),
        (None, "Trash", "invalid_input"),
    ],
    ids=["marked_but_not_configured", "the_configured_target", "the_marked_target"],
)
def test_nothing_is_trashed_out_of_a_trash_folder(
    w: SimpleNamespace,
    box: Box,
    tmp_path: Path,
    configured: str | None,
    source: str,
    code: str,
) -> None:
    for name in ("Trash", "Old"):
        for message in list(box.folders["INBOX"].messages.values())[:2]:
            box.deliver(name, message)
    _not_proposed(Harness(w, box, tmp_path, trash_folder=configured), code, source)


def _second(box: Box) -> None:
    _mark(box, "Old", "\\Trash")


def _moved(box: Box) -> None:
    _mark(box, "Trash")
    _mark(box, "Old", "\\Trash")


@pytest.mark.parametrize(
    ("configured", "change", "code"),
    [
        (None, _second, "refused"),
        (None, lambda box: _mark(box, "Trash"), "refused"),
        (None, _moved, "state_changed"),
        ("Old", lambda box: box.folders.pop("Old"), "state_changed"),
    ],
    ids=["second_appears", "attribute_goes", "attribute_moves", "configured_goes"],
)
def test_a_trash_folder_that_changed_before_the_commit(
    w: SimpleNamespace,
    box: Box,
    tmp_path: Path,
    configured: str | None,
    change: Callable[[Box], Any],
    code: str,
) -> None:
    harness = Harness(w, box, tmp_path, trash_folder=configured)
    proposal = harness.approved("trash", _request(harness))
    change(box)
    _error(harness, lambda: harness.engine.commit(proposal), code)
    assert harness.audit_lines()[-1]["error_code"] == code


@pytest.mark.parametrize("change", [_second, _unselectable], ids=["second_appears", "unselectable"])
@pytest.mark.parametrize("message_gone", [True, False], ids=["message_gone", "alone"])
def test_a_missing_message_wins_over_the_trash_rules(
    harness: Harness, box: Box, change: Callable[[Box], Any], message_gone: bool
) -> None:
    proposal = harness.approved("trash", _request(harness))
    change(box)
    if message_gone:
        box.folders["INBOX"].messages.pop(2)
    code = "state_changed" if message_gone else "refused"
    _error(harness, lambda: harness.engine.commit(proposal), code)


@pytest.mark.parametrize(
    ("change", "command", "reply"),
    [
        (None, "STATUS", "{tag} OK done\r\n"),
        (_second, "STATUS", "{tag} OK done\r\n"),
        (_second, "UID SEARCH", "{tag} NO no\r\n"),
    ],
    ids=["empty_status", "second_and_empty_status", "second_and_search_no"],
)
def test_a_later_failed_read_does_not_replace_a_refusal(
    harness: Harness,
    box: Box,
    change: Callable[[Box], Any] | None,
    command: str,
    reply: str,
) -> None:
    proposal = harness.approved("trash", _request(harness))
    if change:
        change(box)
    box.script(command, [reply])
    _error(harness, lambda: harness.engine.commit(proposal), "refused")
    assert harness.audit_lines()[-1]["error_code"] == "refused"
    assert box.writes() == []


@pytest.mark.parametrize(
    ("configured", "marked", "target"),
    [
        (None, ("Trash",), "Trash"),
        (None, ("Trash", "Old"), "Old"),
        ("Old", (), "Old"),
        ("Old", ("Trash",), "Old"),
        ("Old", ("Trash",), "Trash"),
    ],
    ids=["marked", "one_of_several", "configured", "configured_over_marked", "marked_not_chosen"],
)
def test_move_cannot_reach_a_trash_folder_without_trash_enabled(
    w: SimpleNamespace,
    box: Box,
    tmp_path: Path,
    configured: str | None,
    marked: tuple[str, ...],
    target: str,
) -> None:
    _mark(box, "Trash")
    for name in marked:
        _mark(box, name, "\\Trash")
    harness = Harness(
        w, box, tmp_path, operations={"move": w.move.OPERATION}, trash_folder=configured
    )
    request = _request(harness, target=target)
    assert "Trash folder" in _error(harness, lambda: harness.propose("move", request))


def test_a_hostile_trash_folder_name_travels_as_one_quoted_name(harness: Harness, box: Box) -> None:
    name = 'Bin "x" \\ R&D a) (b {3}'
    _mark(box, "Trash")
    box.add(name, special=["\\Trash"])
    proposed = harness.propose("trash", _request(harness))
    assert proposed.folders[1].name == name
    harness.decide(proposed.proposal_id)
    assert harness.engine.commit(proposed.proposal_id).outcome.outcome == "done"
    assert box.writes() == [f"UID MOVE 1,2 {quoted(name)}"]


LINES = {
    "UID MOVE": 'UID MOVE 1,2 "Trash"',
    "UID COPY": 'UID COPY 1,2 "Trash"',
    "UID STORE": r"UID STORE 1,2 +FLAGS.SILENT (\Deleted)",
    "UID EXPUNGE": "UID EXPUNGE 1,2",
}


@pytest.mark.parametrize(
    ("command", "fault", "statuses", "outcome"),
    [
        ("UID MOVE", "no", ["refused"], "not_done"),
        ("UID MOVE", "drop_during", ["unknown"], "unknown"),
        ("UID COPY", "stall", ["unknown"], "unknown"),
        ("UID STORE", "no", ["ok", "refused"], "partial"),
        ("UID EXPUNGE", "deadline", ["ok", "ok", "unknown"], "unknown"),
    ],
)
def test_a_fault_is_reported_and_not_retried(
    w: SimpleNamespace,
    box: Box,
    tmp_path: Path,
    command: str,
    fault: str,
    statuses: list[str],
    outcome: str,
) -> None:
    limits = Limits(imap_read_seconds=1) if fault == "stall" else None
    harness = Harness(w, box, tmp_path, limits=limits)
    if command != "UID MOVE":
        box.server.capabilities.remove("MOVE")
    if fault == "deadline":
        box.before(command, harness.expire_deadline)
    box.fail(command, "stall" if fault == "deadline" else fault)
    proposal = harness.approved("trash", _request(harness))
    result = harness.engine.commit(proposal).outcome
    sent = [command] if command == "UID MOVE" else ["UID COPY", "UID STORE", "UID EXPUNGE"]
    assert box.writes() == [LINES[c] for c in sent[: sent.index(command) + 1]]
    assert [s.status for s in result.steps] == statuses
    assert result.outcome == outcome
    assert box.pending(command) == 0
