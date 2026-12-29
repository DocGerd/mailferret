"""The ``move`` operation on the scripted mailbox (A§2.5.6; T-14, T-26, T-27, T-29, T-32)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mailferret.imap import SessionError
from mailferret.limits import Limits
from mailferret.query.deadline import Deadline
from tests.support.write_boxes import CAPABILITIES, Box, Harness, Message, quoted

MOVE, COPY, STORE, EXPUNGE = "UID MOVE", "UID COPY", "UID STORE", "UID EXPUNGE"
MOVE_LINE = 'UID MOVE 1,2 "Archive"'
COPY_LINE = 'UID COPY 1,2 "Archive"'
STORE_LINE = r"UID STORE 1,2 +FLAGS.SILENT (\Deleted)"
EXPUNGE_LINE = "UID EXPUNGE 1,2"
FALLBACK_LINES = [COPY_LINE, STORE_LINE, EXPUNGE_LINE]
SUBJECTS = {1: "s1", 2: "s2", 3: "s3"}


def _fill(box: Box) -> None:
    """``INBOX`` with three messages told apart by their subjects."""
    for subject in SUBJECTS.values():
        box.deliver("INBOX", Message(subject=subject))


@pytest.fixture
def box(make_box: Callable[..., Box]) -> Box:
    made = make_box()
    _fill(made)
    made.add("Archive", special=["\\Archive"])
    made.add("Trash", special=["\\Trash"])
    made.add("Old")
    return made


@pytest.fixture
def harness(w: SimpleNamespace, box: Box, tmp_path: Path) -> Harness:
    return Harness(w, box, tmp_path)


def _request(
    harness: Harness,
    uids: tuple[int, ...] = (1, 2),
    target: str | None = "Archive",
    source: str = "INBOX",
    uidvalidity: int | None = None,
) -> Any:
    if uidvalidity is None:
        folder = harness.box.folders.get(source)
        uidvalidity = folder.uidvalidity if folder else 1
    return harness.w.move.MoveRequest(source, uidvalidity, uids, target)


def _fallback(box: Box) -> None:
    box.server.capabilities.remove("MOVE")


def _commit(harness: Harness, request: Any = None) -> Any:
    proposal = harness.approved("move", request or _request(harness))
    before = harness.box.server.connections
    result = harness.engine.commit(proposal).outcome
    # One connection, nothing retried, never CLOSE or a plain EXPUNGE.
    assert harness.box.server.connections == before + 1
    lines = harness.box.commands(before + 1)
    assert not any(line.startswith(("CLOSE", "EXPUNGE")) for line in lines)
    return result


def _subjects(box: Box, folder: str) -> set[str]:
    return {m.subject for m in box.folders[folder].messages.values()}


def _check_truth(
    box: Box, result: Any, target: str = "Archive", removed: tuple[int, ...] = ()
) -> None:
    """No message is lost, and no state claims more than the mailbox shows.

    ``removed``: the UIDs another client deleted.
    """
    source, copies = _subjects(box, "INBOX"), _subjects(box, target)
    assert {s for uid, s in SUBJECTS.items() if uid not in removed} <= source | copies
    for message in result.messages:
        subject = SUBJECTS[message.uid]
        match message.state:
            case "moved":
                assert subject not in source and subject in copies
            case "in_source":
                assert subject in source
            case "copied" | "copied_marked_deleted":
                assert subject in source and subject in copies
        if message.state == "copied_marked_deleted":
            assert "\\Deleted" in box.folders["INBOX"].messages[message.uid].flags
        if message.new_uid is not None:
            assert message.folder == target
            assert message.uidvalidity == box.folders[target].uidvalidity
            assert box.folders[target].messages[message.new_uid].subject == subject


def _states(result: Any) -> list[tuple[int, str, int | None]]:
    return [(m.uid, m.state, m.new_uid) for m in result.messages]


def _statuses(result: Any) -> list[str]:
    return [step.status for step in result.steps]


def _error(harness: Harness, call: Callable[[], Any], code: str) -> Any:
    with pytest.raises(harness.w.api.WriteError) as err:
        call()
    assert err.value.code == code
    assert harness.box.writes() == []
    return err.value


# -- the two methods ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("fallback", "writes"), [(False, [MOVE_LINE]), (True, FALLBACK_LINES)], ids=["move", "copy"]
)
def test_a_move_sends_exactly_its_commands(
    harness: Harness, box: Box, fallback: bool, writes: list[str]
) -> None:
    if fallback:
        _fallback(box)
    result = _commit(harness)
    assert box.writes() == writes
    assert _states(result) == [(1, "moved", 1), (2, "moved", 2)]
    assert (result.outcome, result.notes) == ("done", ())
    assert box.uids("INBOX") == [3]
    _check_truth(box, result)


def test_the_preview_names_the_method_and_each_message(harness: Harness, box: Box) -> None:
    box.folders["INBOX"].messages[2].sender = "other@example.com"
    proposed = harness.propose("move", _request(harness, (2, 1)))
    assert (proposed.method, proposed.count) == ("move", 2)
    assert proposed.uidvalidity == box.folders["INBOX"].uidvalidity
    assert [(f.role, f.name) for f in proposed.folders] == [
        ("source", "INBOX"),
        ("target", "Archive"),
    ]
    assert [(m.uid, m.size, m.subject, m.sender) for m in proposed.messages] == [
        (2, 100, "s2", "other@example.com"),
        (1, 100, "s1", "sender@example.com"),
    ]
    assert proposed.messages[0].date.startswith("2026-07-17T")
    assert (proposed.facts, proposed.notes) == ({}, ())
    assert box.writes() == []


def test_a_message_that_cannot_be_summarised_is_noted(harness: Harness, box: Box) -> None:
    box.script("UID FETCH", ["{tag} OK done\r\n"])
    proposed = harness.propose("move", _request(harness))
    assert proposed.notes == ("message_unreadable",)


def test_without_move_the_method_is_copy_delete(harness: Harness, box: Box) -> None:
    _fallback(box)
    assert harness.propose("move", _request(harness)).method == "copy_delete"


def test_a_server_with_neither_method_is_refused_at_proposal(harness: Harness, box: Box) -> None:
    _fallback(box)
    box.server.capabilities.remove("UIDPLUS")
    _error(harness, lambda: harness.propose("move", _request(harness)), "refused")
    # The operation itself, without the engine's check of the plan behind it.
    plan = harness.w.move.OPERATION.plan
    deadline = Deadline.from_limits(harness.limits)
    _error(
        harness,
        lambda: harness.read(lambda s: plan(s, _request(harness), harness.policy, deadline)),
        "refused",
    )


# -- faults at every write command -------------------------------------------------------------

FAULTS = ["no", "bad", "drop_before", "drop_during", "drop_after", "stall", "deadline"]
# Step statuses, the state of both messages, outcome, new refs, notes.
Row = tuple[list[str], str, str, bool, tuple[str, ...]]


def _expected(command: str, fault: str) -> Row:
    refused = fault in ("no", "bad")
    answered = fault == "drop_after"
    unread = ("read_back_failed",)
    flags = ("flag_state_unknown",)
    if command in (MOVE, COPY):
        if refused:
            return ["refused"], "in_source", "not_done", False, ()
        if not answered:
            return ["unknown"], "unknown", "unknown", False, ()
        if command == MOVE:
            return ["ok"], "moved", "unknown", True, unread
        return ["ok", "unknown"], "copied", "unknown", True, flags
    if command == STORE:
        if refused:
            return ["ok", "refused"], "copied", "partial", True, flags
        if answered:
            return ["ok", "ok", "unknown"], "unknown", "unknown", True, ()
        return ["ok", "unknown"], "copied", "unknown", True, flags
    if refused:
        return ["ok", "ok", "refused"], "copied_marked_deleted", "partial", True, ()
    if answered:
        return ["ok", "ok", "ok"], "moved", "unknown", True, unread
    return ["ok", "ok", "unknown"], "unknown", "unknown", True, ()


@pytest.mark.parametrize("fault", FAULTS)
@pytest.mark.parametrize("command", [MOVE, COPY, STORE, EXPUNGE])
def test_a_fault_at_each_write_command(
    w: SimpleNamespace, box: Box, tmp_path: Path, command: str, fault: str
) -> None:
    limits = Limits(imap_read_seconds=1) if fault == "stall" else None
    harness = Harness(w, box, tmp_path, limits=limits)
    if command != MOVE:
        _fallback(box)
    if fault == "deadline":
        box.before(command, harness.expire_deadline)
    box.fail(command, "stall" if fault == "deadline" else fault)
    result = _commit(harness)
    statuses, state, outcome, refs, notes = _expected(command, fault)
    lines = [MOVE_LINE] if command == MOVE else FALLBACK_LINES
    upto = next(i for i, line in enumerate(lines) if line.startswith(command)) + 1
    assert box.writes() == lines[:upto]
    assert _statuses(result) == statuses
    assert _states(result) == [(uid, state, uid if refs else None) for uid in (1, 2)]
    assert (result.outcome, result.notes) == (outcome, notes)
    assert box.pending(command) == 0
    _check_truth(box, result)


@pytest.mark.parametrize(
    ("command", "refusal", "state"),
    [
        (None, False, "moved"),
        (MOVE, False, "moved"),
        (MOVE, True, "unknown"),
        (COPY, True, "unknown"),
        (STORE, True, "copied"),
        (EXPUNGE, True, "unknown"),
        (EXPUNGE, False, "moved"),
    ],
)
@pytest.mark.parametrize("fault", ["drop_before", "no"])
def test_a_failing_read_back_claims_only_what_the_answers_show(
    harness: Harness, box: Box, command: str | None, refusal: bool, state: str, fault: str
) -> None:
    """``command`` None: the fallback with every step answered OK."""
    if command != MOVE:
        _fallback(box)
    proposal = harness.approved("move", _request(harness))
    if refusal:
        box.fail(str(command), "no")
    # The recheck searches first.
    box.fail("UID SEARCH", fault, after=1)
    result = harness.engine.commit(proposal).outcome
    assert box.pending("UID SEARCH") == 0
    # A refused STORE after an OK COPY is partial on the answers alone.
    assert result.outcome == ("partial" if state == "copied" else "unknown")
    assert "read_back_failed" in result.notes
    assert [m.state for m in result.messages] == [state, state]
    _check_truth(box, result)


# -- COPYUID -----------------------------------------------------------------------------------


def _code(sources: str, targets: str, shift: int = 0) -> Callable[..., str]:
    return lambda validity, *_: f"[COPYUID {validity + shift} {sources} {targets}]"


MALFORMED: dict[str, Any] = {
    "absent": "absent",
    "lengths": "malformed",
    "huge": "huge",
    "wrong_validity": _code("1,2", "1,2", shift=1),
    "foreign_source": _code("1,3", "1,2"),
    "descending": _code("2:1", "1:2"),
    "over_the_bound": _code("1:5", "1:5"),
    "two_targets_of_one_source": _code("1,1,2", "1,3,2"),
    "one_target_of_two_sources": _code("1,2", "1,1"),
}


@pytest.mark.parametrize("copyuid", MALFORMED.values(), ids=list(MALFORMED))
@pytest.mark.parametrize("fallback", [False, True], ids=["move", "copy"])
def test_an_unreadable_copyuid_counts_as_none(
    harness: Harness, box: Box, fallback: bool, copyuid: Any
) -> None:
    if fallback:
        _fallback(box)
    box.copyuid = copyuid
    result = _commit(harness)
    if fallback:
        assert box.writes() == [COPY_LINE]
        assert _states(result) == [(1, "copied", None), (2, "copied", None)]
        assert (result.outcome, result.notes) == ("partial", ("copy_not_confirmed",))
        assert box.uids("INBOX") == [1, 2, 3]
    else:
        assert box.writes() == [MOVE_LINE]
        assert _states(result) == [(1, "moved", None), (2, "moved", None)]
        assert (result.outcome, result.notes) == ("done", ())
    _check_truth(box, result)


@pytest.mark.parametrize("fallback", [False, True], ids=["move", "copy"])
def test_a_short_copyuid(harness: Harness, box: Box, fallback: bool) -> None:
    if fallback:
        _fallback(box)
        _copy_only_the_first(box)
    else:
        box.copyuid = "short"
    result = _commit(harness)
    if fallback:
        assert box.writes() == [COPY_LINE]
        assert _states(result) == [(1, "copied", 1), (2, "in_source", None)]
        assert result.notes == ("copy_not_confirmed",)
        assert _subjects(box, "Archive") == {"s1"}
    else:
        # The server's own list of what it moved leaves the second one out.
        assert box.writes() == [MOVE_LINE]
        assert _states(result) == [(1, "moved", 1), (2, "unknown", None)]
    assert result.outcome == "partial"
    _check_truth(box, result)


def test_a_short_copyuid_and_no_read_back(harness: Harness, box: Box) -> None:
    box.copyuid = "short"
    box.fail(MOVE, "drop_after")
    result = _commit(harness)
    assert _states(result) == [(1, "moved", 1), (2, "unknown", None)]
    assert result.outcome == "unknown"
    _check_truth(box, result)


def _commit_without_read_back(harness: Harness) -> Any:
    proposal = harness.approved("move", _request(harness))
    # The recheck searches first.
    harness.box.fail("UID SEARCH", "no", after=1)
    result = harness.engine.commit(proposal).outcome
    assert harness.box.pending("UID SEARCH") == 0
    assert "read_back_failed" in result.notes
    return result


def test_a_partial_copy_and_no_read_back(harness: Harness, box: Box) -> None:
    _fallback(box)
    _copy_only_the_first(box)
    result = _commit_without_read_back(harness)
    assert _states(result) == [(1, "copied", 1), (2, "unknown", None)]
    assert result.outcome == "unknown"
    _check_truth(box, result)


@pytest.mark.parametrize(
    ("copyuid", "states"),
    [
        ("normal", [(1, "unknown", None), (2, "copied", 1)]),
        ("absent", [(1, "unknown", None), (2, "unknown", None)]),
    ],
)
def test_a_removed_message_is_not_claimed_without_a_read_back(
    harness: Harness, box: Box, copyuid: str, states: list[tuple[int, str, int | None]]
) -> None:
    _fallback(box)
    box.copyuid = copyuid
    box.before(COPY, lambda: box.folders["INBOX"].messages.pop(1))
    result = _commit_without_read_back(harness)
    assert _states(result) == states
    assert result.outcome == "unknown"
    _check_truth(box, result, removed=(1,))


def _refused_copy(box: Box, named: tuple[int, ...]) -> None:
    """A COPY that copies ``named``, says so, and answers NO all the same."""
    validity = box.folders["Archive"].uidvalidity
    uids = ",".join(map(str, named))
    box.before(COPY, lambda: _by_hand(box, remove=False, uids=named))
    box.script(COPY, [f"* OK [COPYUID {validity} {uids} {uids}] x\r\n", "{tag} NO refused\r\n"])


@pytest.mark.parametrize("named", [(1, 2), (1,)], ids=["all", "one"])
def test_a_refused_copy_that_names_copies(
    harness: Harness, box: Box, named: tuple[int, ...]
) -> None:
    _fallback(box)
    _refused_copy(box, named)
    result = _commit(harness)
    assert box.writes() == [COPY_LINE]
    second = (2, "copied", 2) if 2 in named else (2, "in_source", None)
    assert _states(result) == [(1, "copied", 1), second]
    assert result.outcome == "partial"
    _check_truth(box, result)


def test_a_refused_copy_of_a_message_then_removed_is_unknown(harness: Harness, box: Box) -> None:
    """A refused COPY is not taken as proof of where a vanished message went."""
    _fallback(box)
    _refused_copy(box, (1, 2))
    box.before(COPY, lambda: box.folders["INBOX"].messages.pop(1))
    result = _commit(harness)
    assert _states(result) == [(1, "unknown", 1), (2, "copied", 2)]
    assert result.outcome == "partial"
    _check_truth(box, result, removed=(1,))


@pytest.mark.parametrize("fallback", [False, True], ids=["move", "copy"])
def test_a_first_command_the_guard_holds_back_is_not_done(
    harness: Harness, box: Box, fallback: bool
) -> None:
    if fallback:
        _fallback(box)
    proposal = harness.approved("move", _request(harness))
    box.script(
        "UID SEARCH",
        ["* SEARCH 1 2\r\n", "* OK [read-only] now\r\n", "{tag} OK done\r\n"],
    )
    result = harness.engine.commit(proposal).outcome
    assert box.writes() == []
    assert result.steps == ()
    assert _states(result) == [(1, "unknown", None), (2, "unknown", None)]
    assert (result.outcome, result.notes) == ("not_done", ("command_not_sent",))
    _check_truth(box, result)


@pytest.mark.parametrize("fallback", [False, True], ids=["move", "copy"])
def test_a_repeated_copyuid_pair_counts_once(harness: Harness, box: Box, fallback: bool) -> None:
    if fallback:
        _fallback(box)
    box.copyuid = "repeated"
    result = _commit(harness)
    assert _states(result) == [(1, "moved", 1), (2, "moved", 2)]
    assert result.outcome == "done"
    _check_truth(box, result)


def _by_hand(box: Box, *, remove: bool, uids: tuple[int, ...] = (1, 2)) -> None:
    """What a scripted MOVE or COPY does to the mailbox."""
    source = box.folders["INBOX"]
    for uid in uids:
        if uid not in source.messages:
            continue
        box.deliver("Archive", Message(subject=source.messages[uid].subject))
        if remove:
            del source.messages[uid]


def _copy_only_the_first(box: Box) -> None:
    validity = box.folders["Archive"].uidvalidity
    box.before(COPY, lambda: _by_hand(box, remove=False, uids=(1,)))
    box.script(COPY, [f"{{tag}} OK [COPYUID {validity} 1 1] done\r\n"])


def test_copyuid_lines_that_differ_leave_the_states_and_give_no_refs(
    harness: Harness, box: Box
) -> None:
    validity = box.folders["Archive"].uidvalidity
    box.before(MOVE, lambda: _by_hand(box, remove=True))
    box.script(
        MOVE,
        [
            f"* OK [COPYUID {validity} 1 1] moved\r\n",
            f"* OK [COPYUID {validity} 2 2] moved\r\n",
            "{tag} OK done\r\n",
        ],
    )
    result = _commit(harness)
    assert _states(result) == [(1, "moved", None), (2, "moved", None)]
    assert result.outcome == "done"
    _check_truth(box, result)


def test_read_only_during_the_copy_leaves_the_originals(harness: Harness, box: Box) -> None:
    """imaplib raises before the STORE leaves."""
    _fallback(box)
    validity = box.folders["Archive"].uidvalidity
    box.before(COPY, lambda: _by_hand(box, remove=False))
    box.script(
        COPY,
        ["* OK [READ-ONLY] now\r\n", f"{{tag}} OK [COPYUID {validity} 1,2 1,2] done\r\n"],
    )
    result = _commit(harness)
    assert box.writes() == [COPY_LINE]
    assert _statuses(result) == ["ok", "unknown"]
    assert _states(result) == [(1, "copied", 1), (2, "copied", 2)]
    assert (result.outcome, result.notes) == ("unknown", ("flag_state_unknown",))
    _check_truth(box, result)


@pytest.mark.parametrize(("command", "state"), [(STORE, "copied_marked_deleted"), (COPY, "copied")])
def test_a_command_the_guard_holds_back_takes_nothing_from_what_was_confirmed(
    harness: Harness, box: Box, command: str, state: str
) -> None:
    """Lower case passes imaplib, so only the guard sees the read-only code."""
    _fallback(box)
    validity = box.folders["Archive"].uidvalidity
    done = "{tag} OK done\r\n"
    if command == COPY:
        box.before(COPY, lambda: _by_hand(box, remove=False))
        done = f"{{tag}} OK [COPYUID {validity} 1,2 1,2] done\r\n"
    else:

        def flag() -> None:
            for uid in (1, 2):
                box.folders["INBOX"].messages[uid].flags.add("\\Deleted")

        box.before(STORE, flag)
    box.script(command, ["* OK [read-only] now\r\n", done])
    result = _commit(harness)
    assert box.writes() == FALLBACK_LINES[: 1 if command == COPY else 2]
    assert _states(result) == [(1, state, 1), (2, state, 2)]
    assert (result.outcome, result.notes) == ("partial", ("command_not_sent",))
    _check_truth(box, result)


@pytest.mark.parametrize("copyuid", ["normal", "absent"])
def test_a_move_of_part_of_the_set(harness: Harness, box: Box, copyuid: str) -> None:
    box.move_only, box.copyuid = 1, copyuid
    result = _commit(harness)
    assert box.writes() == [MOVE_LINE]
    named = copyuid == "normal"
    # Without a COPYUID nothing says where a message that is gone went.
    assert _states(result) == [
        (1, "moved" if named else "unknown", 1 if named else None),
        (2, "in_source", None),
    ]
    assert result.outcome == ("partial" if named else "unknown")
    assert result.steps[0].server_code == "LIMIT"
    _check_truth(box, result)


def test_a_refused_move_that_moved_everything_is_partial(harness: Harness, box: Box) -> None:
    validity = box.folders["Archive"].uidvalidity
    box.before(MOVE, lambda: _by_hand(box, remove=True))
    box.script(MOVE, [f"* OK [COPYUID {validity} 1,2 1,2] x\r\n", "{tag} NO refused\r\n"])
    result = _commit(harness)
    assert _states(result) == [(1, "moved", 1), (2, "moved", 2)]
    assert result.outcome == "partial"
    _check_truth(box, result)


def test_a_refused_move_with_copyuid_and_no_read_back_is_unknown(
    harness: Harness, box: Box
) -> None:
    validity = box.folders["Archive"].uidvalidity
    box.before(MOVE, lambda: _by_hand(box, remove=True))
    box.script(MOVE, [f"* OK [COPYUID {validity} 1,2 1,2] x\r\n", "{tag} NO refused\r\n"])
    result = _commit_without_read_back(harness)
    assert _states(result) == [(1, "unknown", 1), (2, "unknown", 2)]
    assert result.outcome == "unknown"
    _check_truth(box, result)


def test_a_refused_copy_with_copyuid_and_no_read_back_is_unknown(
    harness: Harness, box: Box
) -> None:
    _fallback(box)
    _refused_copy(box, (1, 2))
    result = _commit_without_read_back(harness)
    assert _states(result) == [(1, "unknown", 1), (2, "unknown", 2)]
    assert result.outcome == "unknown"
    _check_truth(box, result)


@pytest.mark.parametrize("answer", ["NO", "OK"])
def test_a_move_that_left_the_originals_is_copied(harness: Harness, box: Box, answer: str) -> None:
    validity = box.folders["Archive"].uidvalidity
    box.before(MOVE, lambda: _by_hand(box, remove=False))
    box.script(MOVE, [f"* OK [COPYUID {validity} 1,2 1,2] x\r\n", f"{{tag}} {answer} done\r\n"])
    result = _commit(harness)
    assert _states(result) == [(1, "copied", 1), (2, "copied", 2)]
    assert result.outcome == "partial"
    _check_truth(box, result)


def test_a_move_answered_ok_that_left_the_originals_uncopied(harness: Harness, box: Box) -> None:
    box.script(MOVE, ["{tag} OK done\r\n"])
    result = _commit(harness)
    assert _states(result) == [(1, "in_source", None), (2, "in_source", None)]
    assert result.outcome == "partial"
    _check_truth(box, result)


def test_a_message_the_expunge_left_is_copied(harness: Harness, box: Box) -> None:
    _fallback(box)
    box.before(EXPUNGE, lambda: box.folders["INBOX"].messages[1].flags.clear())
    result = _commit(harness)
    assert _states(result) == [(1, "copied", 1), (2, "moved", 2)]
    assert (result.outcome, result.notes) == ("partial", ("flag_state_unknown",))
    _check_truth(box, result)


@pytest.mark.parametrize(
    ("command", "refused", "states"),
    [
        # Gone before the MOVE or COPY, so no COPYUID names it.
        (MOVE, False, ["unknown", "moved"]),
        (COPY, False, ["unknown", "copied"]),
        (MOVE, True, ["unknown", "in_source"]),
        (COPY, True, ["unknown", "in_source"]),
    ],
)
def test_a_message_another_client_removed_is_never_claimed(
    harness: Harness, box: Box, command: str, refused: bool, states: list[str]
) -> None:
    if command == COPY:
        _fallback(box)
    box.before(command, lambda: box.folders["INBOX"].messages.pop(1))
    if refused:
        box.fail(command, "no")
    result = _commit(harness)
    assert [m.state for m in result.messages] == states
    assert box.writes() == [MOVE_LINE if command == MOVE else COPY_LINE]
    assert result.outcome == ("unknown" if refused else "partial")
    _check_truth(box, result, removed=(1,))


def test_a_copy_of_a_removed_message_is_moved(harness: Harness, box: Box) -> None:
    _fallback(box)
    box.before(STORE, lambda: box.folders["INBOX"].messages.pop(1))
    result = _commit(harness)
    assert _states(result) == [(1, "moved", 1), (2, "moved", 2)]
    _check_truth(box, result)


# -- refs, limits and the folder rules ---------------------------------------------------------


@pytest.mark.parametrize("uids", [(), (1, 1)])
def test_no_uid_or_one_twice_is_invalid_before_any_command(
    harness: Harness, uids: tuple[int, ...]
) -> None:
    """The session is None, so any command would fail."""
    with pytest.raises(harness.w.api.WriteError) as err:
        harness.w.move.OPERATION.plan(None, _request(harness, uids), harness.policy, None)
    assert err.value.code == "invalid_input"


def test_one_message_over_the_cap_is_refused_before_any_command(
    w: SimpleNamespace, box: Box, tmp_path: Path
) -> None:
    """L-94; the session is None, so any command would fail."""
    harness = Harness(w, box, tmp_path, max_messages=2)
    with pytest.raises(w.api.WriteError) as err:
        w.move.OPERATION.plan(None, _request(harness, (1, 2, 3)), harness.policy, None)
    assert (err.value.code, err.value.limit) == ("limit_exceeded", "L-94")
    assert harness.propose("move", _request(harness, (1, 2))).count == 2


def test_refs_of_another_uidvalidity_are_invalid(harness: Harness, box: Box) -> None:
    stale = box.folders["INBOX"].uidvalidity + 7
    _error(
        harness,
        lambda: harness.propose("move", _request(harness, uidvalidity=stale)),
        "invalid_input",
    )


def test_a_missing_message_is_not_found(harness: Harness) -> None:
    _error(harness, lambda: harness.propose("move", _request(harness, (1, 9))), "not_found")


@pytest.mark.parametrize("target", ["INBOX", "inbox"])
def test_the_source_as_target_is_invalid(harness: Harness, target: str) -> None:
    _error(
        harness,
        lambda: harness.propose("move", _request(harness, target=target)),
        "invalid_input",
    )


def test_a_request_without_a_target_is_invalid(harness: Harness) -> None:
    _error(
        harness,
        lambda: harness.propose("move", _request(harness, target=None)),
        "invalid_input",
    )


def _odd_box(make_box: Callable[..., Box]) -> Box:
    box = make_box(CAPABILITIES)
    box.namespaces = ([("", "/")], [("Others/", "/")], [("Shared/", "/")])
    for name, attribute in (
        ("Sent", "\\Sent"),
        ("Junk", "\\Junk"),
        ("Drafts", "\\Drafts"),
        ("All", "\\All"),
        ("Trash", "\\Trash"),
    ):
        box.add(name, special=[attribute], messages=1)
    for name in ("Keep", "Keep/Below", "Shared/team", "Others/bob"):
        box.add(name, messages=1)
    box.add("Hollow", "\\Noselect")
    box.deliver("INBOX", Message())
    return box


REFUSED = ["All", "Keep", "Keep/Below", "Shared/team", "Others/bob"]


@pytest.mark.parametrize(
    ("name", "code"),
    # A folder that cannot be selected does not answer to its name at all.
    [*((name, "refused") for name in (*REFUSED, "Trash")), ("Hollow", "not_found")],
)
def test_a_folder_the_matrix_refuses_as_target(
    w: SimpleNamespace, make_box: Callable[..., Box], tmp_path: Path, name: str, code: str
) -> None:
    harness = Harness(w, _odd_box(make_box), tmp_path, protected_folders=("Keep",))
    _error(harness, lambda: harness.propose("move", _request(harness, (1,), target=name)), code)


@pytest.mark.parametrize("name", REFUSED)
def test_a_folder_the_matrix_refuses_as_source(
    w: SimpleNamespace, make_box: Callable[..., Box], tmp_path: Path, name: str
) -> None:
    harness = Harness(w, _odd_box(make_box), tmp_path, protected_folders=("Keep",))
    request = _request(harness, (1,), target="INBOX", source=name)
    _error(harness, lambda: harness.propose("move", request), "refused")


@pytest.mark.parametrize(
    ("source", "target"),
    [("Trash", "INBOX"), ("Sent", "Junk"), ("Junk", "Drafts"), ("Drafts", "Sent")],
)
def test_the_folders_the_matrix_allows(
    w: SimpleNamespace, make_box: Callable[..., Box], tmp_path: Path, source: str, target: str
) -> None:
    box = _odd_box(make_box)
    harness = Harness(w, box, tmp_path)
    result = _commit(harness, _request(harness, (1,), target=target, source=source))
    assert result.outcome == "done"
    assert box.writes() == [f"UID MOVE 1 {quoted(target)}"]


HOSTILE = ['Say "hi"', "back\\slash", "R&D", "Entw\u00fcrfe \u65e5\u672c", "a) (b {3}"]


@pytest.mark.parametrize("name", HOSTILE)
@pytest.mark.parametrize("fallback", [False, True], ids=["move", "copy"])
def test_hostile_folder_names_travel_as_one_quoted_name(
    harness: Harness, box: Box, name: str, fallback: bool
) -> None:
    if fallback:
        _fallback(box)
    box.add(name)
    result = _commit(harness, _request(harness, target=name))
    assert result.outcome == "done"
    assert box.writes()[0] == f"UID {'COPY' if fallback else 'MOVE'} 1,2 {quoted(name)}"
    assert quoted(name).isascii()
    back = _commit(harness, _request(harness, (1,), target="INBOX", source=name))
    assert back.outcome == "done"
    assert f"SELECT {quoted(name)}" in box.commands()


@pytest.mark.parametrize("name", ["Archive\r\nx9 DELETE Old", "Archive\nOld", "*", "%", ""])
def test_a_name_from_the_model_that_no_folder_has_reaches_no_command(
    harness: Harness, box: Box, name: str
) -> None:
    _error(harness, lambda: harness.propose("move", _request(harness, target=name)), "not_found")
    request = _request(harness, source=name)
    _error(harness, lambda: harness.propose("move", request), "not_found")
    assert not any("DELETE" in line for line in box.commands())
    assert not any(line.startswith(("SELECT", "EXAMINE")) for line in box.commands())


# -- what changed between proposal and commit (T-27) -------------------------------------------


def _recreate(box: Box, name: str) -> None:
    """A new UIDVALIDITY over the same messages, so only that differs."""
    box.folders[name].uidvalidity += 100


def _mark(box: Box, name: str, attribute: str) -> None:
    box.folders[name].attributes = (attribute,)


def _drop(box: Box, *capabilities: str) -> None:
    for capability in capabilities:
        box.server.capabilities.remove(capability)


CHANGES: dict[str, tuple[Callable[[Box], Any], str]] = {
    "source_recreated": (lambda box: _recreate(box, "INBOX"), "state_changed"),
    "target_recreated": (lambda box: _recreate(box, "Archive"), "state_changed"),
    "source_gone": (lambda box: box.folders.pop("Old"), "state_changed"),
    "target_gone": (lambda box: box.folders.pop("Archive"), "state_changed"),
    "one_message_gone": (lambda box: box.folders["INBOX"].messages.pop(2), "state_changed"),
    "move_dropped": (lambda box: _drop(box, "MOVE"), "state_changed"),
    "both_dropped": (lambda box: _drop(box, "MOVE", "UIDPLUS"), "state_changed"),
    "source_read_only": (lambda box: box.read_only.add("INBOX"), "refused"),
    "source_unselectable": (lambda box: box.script("SELECT", ["{tag} NO no\r\n"]), "refused"),
    "source_now_a_view": (lambda box: _mark(box, "INBOX", "\\All"), "refused"),
    "target_now_a_view": (lambda box: _mark(box, "Archive", "\\All"), "refused"),
}


@pytest.mark.parametrize("change", CHANGES)
def test_a_change_before_the_commit_stops_all_of_it(
    harness: Harness, box: Box, change: str
) -> None:
    apply_change, code = CHANGES[change]
    source = "Old" if change == "source_gone" else "INBOX"
    if source == "Old":
        for _ in range(2):
            box.deliver("Old", Message())
    proposal = harness.approved("move", _request(harness, source=source))
    apply_change(box)
    _error(harness, lambda: harness.engine.commit(proposal), code)
    assert harness.audit_lines()[-1]["error_code"] == code


def _no_status(box: Box) -> None:
    box.script("STATUS", ["{tag} NO no\r\n"])


REFUSALS: dict[str, tuple[Callable[[Box], Any], tuple[str, ...]]] = {
    "target_status": (_no_status, ("source_recreated", "one_message_gone", "move_dropped")),
    "source_read_only": (CHANGES["source_read_only"][0], ("target_recreated", "move_dropped")),
    "source_unselectable": (
        CHANGES["source_unselectable"][0],
        ("target_recreated", "move_dropped"),
    ),
}


@pytest.mark.parametrize(
    ("refusal", "change"),
    [(refusal, change) for refusal, (_, changes) in REFUSALS.items() for change in changes],
)
def test_a_changed_fact_wins_over_a_refusal(
    harness: Harness, box: Box, refusal: str, change: str
) -> None:
    proposal = harness.approved("move", _request(harness))
    REFUSALS[refusal][0](box)
    CHANGES[change][0](box)
    _error(harness, lambda: harness.engine.commit(proposal), "state_changed")


def test_an_unreadable_target_status_alone_is_refused(harness: Harness, box: Box) -> None:
    proposal = harness.approved("move", _request(harness))
    _no_status(box)
    _error(harness, lambda: harness.engine.commit(proposal), "refused")


def _empty_status(box: Box) -> None:
    """An OK without a STATUS line also discards the session."""
    box.script("STATUS", ["{tag} OK done\r\n"])


def _search_no(box: Box) -> None:
    box.script("UID SEARCH", ["{tag} NO no\r\n"])


def _select_drops(box: Box) -> None:
    box.fail("SELECT", "drop_before")


@pytest.mark.parametrize(
    "faults",
    [(_empty_status,), (_no_status, _search_no), (_no_status, _select_drops)],
    ids=["empty_status", "search_no", "select_drops"],
)
def test_a_later_failed_read_does_not_replace_a_refusal(
    harness: Harness, box: Box, faults: tuple[Callable[[Box], Any], ...]
) -> None:
    proposal = harness.approved("move", _request(harness))
    for fault in faults:
        fault(box)
    _error(harness, lambda: harness.engine.commit(proposal), "refused")
    assert harness.audit_lines()[-1]["error_code"] == "refused"
    assert box.writes() == []


@pytest.mark.parametrize(
    ("fault", "code"),
    [(_search_no, "command_rejected"), (_select_drops, "connection_dropped")],
    ids=["search_no", "select_drops"],
)
def test_a_failed_read_with_no_refusal_keeps_its_code(
    harness: Harness, box: Box, fault: Callable[[Box], Any], code: str
) -> None:
    proposal = harness.approved("move", _request(harness))
    fault(box)
    with pytest.raises(SessionError) as raised:
        harness.engine.commit(proposal)
    assert raised.value.code == code
    assert harness.audit_lines()[-1]["error_code"] == code
    assert box.writes() == []


def test_a_move_capability_that_appears_is_a_change(harness: Harness, box: Box) -> None:
    _fallback(box)
    proposal = harness.approved("move", _request(harness))
    box.server.capabilities.append("MOVE")
    _error(harness, lambda: harness.engine.commit(proposal), "state_changed")


# -- the seam trash uses -----------------------------------------------------------------------


@pytest.mark.parametrize("change", [None, "name", "facts", "gone"])
def test_another_name_and_resolver_over_the_same_code(
    w: SimpleNamespace, box: Box, tmp_path: Path, change: str | None
) -> None:
    box.add("Bin")
    answer = {"name": "Trash", "found_by": "server"}
    seen: list[Any] = []

    def resolve(view: Any, request: Any) -> Any:
        seen.append(request)
        return answer["name"], {"found_by": answer["found_by"]}

    operation = w.move.MoveOperation("trash", resolve)
    harness = Harness(w, box, tmp_path, operations={"trash": operation})
    request = _request(harness, target=None)
    proposed = harness.propose("trash", request)
    assert (proposed.operation, proposed.facts) == ("trash", {"found_by": "server"})
    assert [f.name for f in proposed.folders] == ["INBOX", "Trash"]
    harness.decide(proposed.proposal_id)
    if change == "name":
        answer["name"] = "Bin"
    if change == "facts":
        answer["found_by"] = "config"
    if change == "gone":
        # This resolver would still name it.
        del box.folders["Trash"]
    if change:
        _error(harness, lambda: harness.engine.commit(proposed.proposal_id), "state_changed")
    else:
        # The matrix saw "trash": "move" may not use this folder as a target.
        assert harness.engine.commit(proposed.proposal_id).outcome.outcome == "done"
        assert box.writes() == ['UID MOVE 1,2 "Trash"']
    assert seen == [request] * (1 if change == "gone" else 2)
