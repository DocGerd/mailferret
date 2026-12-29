"""Outcomes once a command may have left (A§2.5.5, T-32)."""

from __future__ import annotations

from typing import Any

import pytest

from mailferret.approval import ApprovalError
from mailferret.limits import Limits
from tests.support.write_boxes import Box, Harness, Message
from tests.unit.write.fakes import move_request, operations

MOVE, COPY, STORE, EXPUNGE = "UID MOVE", "UID COPY", "UID STORE", "UID EXPUNGE"
# command, the operation and request that send it, whether the fallback method is needed
STEPS = [
    (MOVE, "move", move_request(), False),
    (COPY, "move", move_request(), True),
    (STORE, "move", move_request(), True),
    (EXPUNGE, "move", move_request(), True),
    ("CREATE", "create_folder", ["a"], False),
    ("DELETE", "delete_folder", "Old", False),
]
FAILURES = ["no", "bad", "drop_before", "drop_during", "drop_after", "stall"]


def _commit(harness: Harness, operation: str, request: Any) -> Any:
    before = harness.box.server.connections
    proposal = harness.approved(operation, request)
    result = harness.engine.commit(proposal).outcome
    # One connection to plan and one to commit: nothing is retried.
    assert harness.box.server.connections == before + 2
    assert harness.connector.logins <= before + 1
    writes = harness.box.writes()
    assert len(writes) == len(set(writes))
    return result


@pytest.mark.parametrize("failure", FAILURES)
@pytest.mark.parametrize(("command", "operation", "request_", "fallback"), STEPS)
def test_a_failure_at_each_write_command(
    harness: Harness,
    box: Box,
    command: str,
    operation: str,
    request_: Any,
    fallback: bool,
    failure: str,
) -> None:
    if fallback:
        box.server.capabilities.remove("MOVE")
    if failure == "stall":
        box.before(command, harness.expire_deadline)
    box.fail(command, failure)
    result = _commit(harness, operation, request_)
    statuses = [step.status for step in result.steps]
    if failure in ("no", "bad"):
        assert statuses[-1] == "refused"
        assert result.outcome == ("partial" if command in (COPY, STORE, EXPUNGE) else "not_done")
    else:
        # Answered, then dropped: the step is ok and the read-back or the next step fails.
        answered = failure == "drop_after" and command in (MOVE, EXPUNGE)
        assert statuses[-1] == ("ok" if answered else "unknown")
        assert result.outcome == "unknown"
    assert [s for s in statuses[:-1] if s != "ok"] == []
    sent = [line for line in box.writes() if line.startswith(command)]
    assert len(sent) == 1
    if failure != "drop_after":
        assert box.writes()[-1] == sent[0]
    last = harness.audit_lines()[-1]
    assert (last["event"], last["outcome"]) == ("result", result.outcome)
    assert harness.files() == []


@pytest.mark.parametrize("command", ["SUBSCRIBE", "UNSUBSCRIBE"])
def test_a_refused_subscription_leaves_the_operation_done(
    harness: Harness, box: Box, command: str
) -> None:
    box.fail(command, "no", code="NOPERM")
    operation, request = (
        ("create_folder", ["a", "a/b"]) if command == "SUBSCRIBE" else ("delete_folder", "Old")
    )
    result = _commit(harness, operation, request)
    assert result.outcome == "done"
    refused = [s for s in result.steps if s.status == "refused"]
    assert [(s.command, s.server_code) for s in refused] == [(command, "NOPERM")]
    if command == "SUBSCRIBE":
        assert "a/b" in box.folders
    else:
        assert "Old" not in box.folders
    assert f"{command.lower()}.refused.noperm" in harness.audit_lines()[-1]["steps"]


def test_a_refused_level_stops_the_sequence(harness: Harness, box: Box) -> None:
    box.fail("CREATE", "no", after=1)
    result = _commit(harness, "create_folder", ["a", "a/b", "a/b/c"])
    assert result.outcome == "partial"
    assert [line.split(" ")[0] for line in box.writes()] == ["CREATE", "SUBSCRIBE", "CREATE"]


@pytest.mark.parametrize("copyuid", ["absent", "short", "malformed", "huge"])
@pytest.mark.parametrize("fallback", [False, True])
def test_a_copyuid_that_does_not_name_every_message(
    harness: Harness, box: Box, copyuid: str, fallback: bool
) -> None:
    if fallback:
        box.server.capabilities.remove("MOVE")
    box.copyuid = copyuid
    result = _commit(harness, "move", move_request())
    if fallback:
        # Copies exist, the originals are untouched.
        assert result.outcome == "partial"
        assert [s.command for s in result.steps] == [COPY]
        assert box.uids("INBOX") == [1, 2, 3]
        assert {m.state for m in result.messages} == {"in_source"}
    else:
        assert result.outcome == "done"
        named = [m for m in result.messages if m.new_uid is not None]
        assert len(named) == (1 if copyuid == "short" else 0)


def test_a_repeated_copyuid_pair_counts_once(harness: Harness, box: Box) -> None:
    box.server.capabilities.remove("MOVE")
    box.copyuid = "repeated"
    result = _commit(harness, "move", move_request())
    assert result.outcome == "done"
    assert [m.new_uid for m in result.messages] == [1, 2]


def test_a_move_of_part_of_the_set(harness: Harness, box: Box) -> None:
    box.move_only = 1
    result = _commit(harness, "move", move_request())
    assert result.outcome == "partial"
    assert [(m.uid, m.state, m.new_uid) for m in result.messages] == [
        (1, "moved", 1),
        (2, "in_source", None),
    ]
    assert result.steps[0].server_code == "LIMIT"


def _sends_only_the_first(harness: Harness, operation: str, claimed: str) -> None:
    def apply(run: Any, plan: Any) -> Any:
        run.send(run.session.scope.steps[0])
        return harness.w.api.Outcome(claimed)

    harness.operations[operation].apply = apply


@pytest.mark.parametrize(
    ("operation", "request_", "fallback"),
    [("move", move_request(), True), ("create_folder", ["a", "a/b"], False)],
)
@pytest.mark.parametrize("claimed", ["done", "not_done"])
def test_a_claim_the_sent_steps_do_not_support_is_partial(
    harness: Harness, box: Box, operation: str, request_: Any, fallback: bool, claimed: str
) -> None:
    if fallback:
        box.server.capabilities.remove("MOVE")
    _sends_only_the_first(harness, operation, claimed)
    result = _commit(harness, operation, request_)
    assert [s.status for s in result.steps] == ["ok"]
    assert result.outcome == "partial"
    assert harness.audit_lines()[-1]["outcome"] == "partial"


@pytest.mark.parametrize("command", ["UID SEARCH", "LOGOUT"])
def test_a_failed_read_back_or_logout_still_gives_a_result(
    harness: Harness, box: Box, command: str
) -> None:
    proposal = harness.approved("move", move_request())
    box.fail(command, "drop_before", after=1 if command == "UID SEARCH" else 0)
    result = harness.engine.commit(proposal).outcome
    assert box.pending(command) == 0
    assert result.outcome == ("unknown" if command == "UID SEARCH" else "done")


@pytest.mark.parametrize(("sends", "expected"), [(0, "not_done"), (1, "unknown")])
def test_an_exception_from_apply_is_a_result(harness: Harness, sends: int, expected: str) -> None:
    def apply(run: Any, plan: Any) -> Any:
        for step in run.session.scope.steps[:sends]:
            run.send(step)
        raise RuntimeError("boom")

    harness.operations["move"].apply = apply
    result = _commit(harness, "move", move_request())
    assert (result.outcome, result.notes) == (expected, ("apply_failed",))
    assert harness.audit_lines()[-1]["outcome"] == expected


def test_nothing_is_sent_after_a_refused_command(harness: Harness, box: Box) -> None:
    sent: list[Any] = []
    lost: list[bool] = []

    def apply(run: Any, plan: Any) -> Any:
        sent.extend(run.send(step) for step in run.session.scope.steps)
        lost.append(run.lost)
        return harness.w.api.Outcome("not_done")

    harness.operations["create_folder"].apply = apply
    box.fail("CREATE", "no")
    result = _commit(harness, "create_folder", ["a", "a/b"])
    assert [s.status for s in sent] == ["refused", "not_sent", "not_sent", "not_sent"]
    assert lost == [False]
    assert (result.outcome, result.notes) == ("not_done", ())


def test_a_command_the_guard_refuses_was_not_sent(harness: Harness, box: Box) -> None:
    sent: list[Any] = []

    def apply(run: Any, plan: Any) -> Any:
        other = harness.w.grammar.Step(harness.w.grammar.WriteVerb.DELETE, "Old")
        sent.extend([run.send(other), run.send(run.session.scope.steps[0])])
        assert run.lost
        return harness.w.api.Outcome("done")

    harness.operations["move"].apply = apply
    result = _commit(harness, "move", move_request())
    assert [s.status for s in sent] == ["not_sent", "not_sent"]
    assert (result.outcome, result.notes) == ("not_done", ("command_not_sent",))
    assert box.writes() == [] and result.steps == ()


def test_a_refusal_by_the_guard_after_every_step_is_partial(harness: Harness) -> None:
    def apply(run: Any, plan: Any) -> Any:
        for step in (*run.session.scope.steps, run.session.scope.steps[0]):
            run.send(step)
        return harness.w.api.Outcome("done")

    harness.operations["move"].apply = apply
    result = _commit(harness, "move", move_request())
    assert (result.outcome, result.notes) == ("partial", ("command_not_sent",))


def test_done_without_an_ok_step_is_not_done(harness: Harness) -> None:
    harness.operations["move"].apply = lambda run, plan: harness.w.api.Outcome("done")
    assert _commit(harness, "move", move_request()).outcome == "not_done"


def test_an_outcome_outside_the_four_is_not_passed_on(harness: Harness) -> None:
    harness.operations["move"].apply = lambda run, plan: harness.w.api.Outcome("fine")
    assert _commit(harness, "move", move_request()).outcome == "not_done"


@pytest.mark.parametrize("failing", ["result", "all"])
def test_an_audit_failure_after_the_write_is_only_a_note(
    harness: Harness, monkeypatch: Any, failing: str
) -> None:
    append = harness.audit.append

    def broken(record: Any) -> None:
        if record.event == "result":
            raise ApprovalError("io") if failing == "result" else RuntimeError("x")
        append(record)

    monkeypatch.setattr(harness.audit, "append", broken)
    result = _commit(harness, "move", move_request())
    assert (result.outcome, result.notes) == ("done", ("audit_incomplete",))
    # What a killed process leaves: `started` without `result`.
    assert harness.events()[-1] == "started"


def test_a_message_delivered_meanwhile_is_not_touched(harness: Harness, box: Box) -> None:
    box.before(MOVE, lambda: box.deliver("INBOX", Message()))
    result = _commit(harness, "move", move_request())
    assert result.outcome == "done" and box.uids("INBOX") == [3, 4]


@pytest.mark.parametrize(("command", "operation", "request_", "fallback"), STEPS)
def test_a_read_timeout_at_each_write_command(
    w: Any, box: Box, tmp_path: Any, command: str, operation: str, request_: Any, fallback: bool
) -> None:
    if fallback:
        box.server.capabilities.remove("MOVE")
    harness = Harness(
        w, box, tmp_path, operations=operations(w), limits=Limits(imap_read_seconds=1)
    )
    box.fail(command, "stall")
    result = _commit(harness, operation, request_)
    assert (result.outcome, result.steps[-1].status) == ("unknown", "unknown")
