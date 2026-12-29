"""The commit sequence of A§2.5.5 (T-16, T-25, T-27)."""

from __future__ import annotations

import dataclasses
import socket
import threading
from types import SimpleNamespace
from typing import Any

import pytest

from mailferret.approval import ApprovalError
from mailferret.imap import ConnectError, ConnectionDropped, LoginRejected
from tests.support.write_boxes import Box, Harness
from tests.unit.write.fakes import move_request


def _error(w: SimpleNamespace, call: Any, code: str) -> Any:
    with pytest.raises(w.api.WriteError) as err:
        call()
    assert err.value.code == code
    return err.value


def _nothing_opened(harness: Harness, connections: int) -> None:
    assert harness.box.server.connections == connections
    assert harness.connector.logins == 0
    assert harness.box.writes() == []


@pytest.mark.parametrize("operation", ["move", "create_folder", "delete_folder"])
def test_a_registered_operation_the_account_has_not_enabled_is_refused(
    harness: Harness, operation: str
) -> None:
    harness.policy = dataclasses.replace(
        harness.policy, operations=harness.policy.operations - {operation}
    )
    harness.engine = harness.new_engine()
    request = {"move": move_request(), "create_folder": ["a"], "delete_folder": "Old"}[operation]
    _error(harness.w, lambda: harness.propose(operation, request), "refused")
    _nothing_opened(harness, 0)


def test_an_approved_move_runs_once_on_one_connection_and_login(harness: Harness, box: Box) -> None:
    proposal = harness.approved("move", move_request())
    before = box.server.connections
    result = harness.engine.commit(proposal)
    assert result.outcome.outcome == "done"
    assert [(m.uid, m.state, m.folder, m.new_uid) for m in result.outcome.messages] == [
        (1, "moved", "Archive", 1),
        (2, "moved", "Archive", 2),
    ]
    assert [(s.command, s.status) for s in result.outcome.steps] == [("UID MOVE", "ok")]
    assert result.outcome.notes == ()
    assert box.server.connections == before + 1
    lines = box.commands(before + 1)
    assert [line.split(" ")[0] for line in lines].count("LOGIN") == 1
    assert box.writes() == ['UID MOVE 1,2 "Archive"']
    assert lines[-1] == "LOGOUT"
    assert not any(line.startswith(("CLOSE", "EXPUNGE")) for line in lines)
    assert harness.events() == ["proposed", "approved", "started", "result"]
    assert harness.audit_lines()[-1]["steps"] == ["move.ok"]
    assert harness.files() == []
    assert harness.timers[-1].interval == 90 and harness.timers[-1].cancelled
    _error(harness.w, lambda: harness.engine.commit(proposal), "proposal_invalid")
    assert box.server.connections == before + 1


@pytest.mark.parametrize(
    ("operation", "request_", "writes"),
    [
        ("create_folder", ["a", "a/b"], ["CREATE", "SUBSCRIBE", "CREATE", "SUBSCRIBE"]),
        ("delete_folder", "Old", ["DELETE", "UNSUBSCRIBE"]),
    ],
)
def test_the_other_plan_shapes_run(
    harness: Harness, box: Box, operation: str, request_: Any, writes: list[str]
) -> None:
    result = harness.engine.commit(harness.approved(operation, request_))
    assert result.outcome.outcome == "done"
    assert [line.split(" ")[0] for line in box.writes()] == writes


def test_without_move_the_copy_delete_shape_runs(harness: Harness, box: Box) -> None:
    box.server.capabilities.remove("MOVE")
    result = harness.engine.commit(harness.approved("move", move_request()))
    assert result.outcome.outcome == "done"
    assert box.writes() == [
        'UID COPY 1,2 "Archive"',
        "UID STORE 1,2 +FLAGS.SILENT (\\Deleted)",
        "UID EXPUNGE 1,2",
    ]
    assert box.uids("INBOX") == [3]
    assert harness.audit_lines()[-1]["steps"] == [
        "copy.ok",
        "store_deleted.ok",
        "expunge.ok",
    ]


@pytest.mark.parametrize("bad", ["", "../x", "0" * 15, "0" * 17, "A" * 16, None, 5])
def test_a_malformed_id_reaches_no_file(harness: Harness, monkeypatch: Any, bad: Any) -> None:
    def touched(*_: Any) -> Any:
        raise AssertionError("the file system was touched")

    monkeypatch.setattr(harness.store, "read_decision", touched)
    monkeypatch.setattr(harness.store, "delete", touched)
    _error(harness.w, lambda: harness.engine.commit(bad), "proposal_invalid")


@pytest.mark.parametrize("operation", ["move", "create_folder", "delete_folder"])
def test_no_write_and_no_connection_without_an_approval(
    harness: Harness, box: Box, operation: str
) -> None:
    request = {"move": move_request(), "create_folder": ["a"], "delete_folder": "Old"}[operation]
    proposal = harness.propose(operation, request).proposal_id
    opened = box.server.connections
    w = harness.w
    _error(w, lambda: harness.engine.commit(proposal), "approval_required")
    _error(w, lambda: harness.engine.commit(proposal), "approval_required")
    harness.decide(proposal, "declined")
    _error(w, lambda: harness.engine.commit(proposal), "proposal_invalid")
    assert harness.files() == []
    assert harness.events()[-1] == "declined"
    _nothing_opened(harness, opened)
    harness.clock.now += 61
    expired = harness.approved(operation, request)
    opened = box.server.connections
    harness.clock.now += 300
    _error(w, lambda: harness.engine.commit(expired), "proposal_invalid")
    _nothing_opened(harness, opened)
    assert {"approved", "expired"} <= set(harness.events())


def test_an_edited_proposal_file_and_a_foreign_decision_do_not_bind(harness: Harness) -> None:
    first = harness.propose("move", move_request()).proposal_id
    second = harness.propose("move", move_request((3,))).proposal_id
    path = harness.directory / "approvals" / f"{first}.proposal.json"
    path.write_bytes(path.read_bytes().replace(b"Archive", b"Archivf"))
    harness.decide(first)
    _error(harness.w, lambda: harness.engine.commit(first), "proposal_invalid")
    harness.decide(second)
    decision = harness.directory / "approvals" / f"{second}.decision.json"
    third = harness.propose("move", move_request((1,))).proposal_id
    copied = decision.read_bytes().replace(second.encode(), third.encode())
    (harness.directory / "approvals" / f"{third}.decision.json").write_bytes(copied)
    (harness.directory / "approvals" / f"{third}.decision.json").chmod(0o600)
    _error(harness.w, lambda: harness.engine.commit(third), "proposal_invalid")
    assert harness.box.writes() == []
    assert "approved" not in harness.events()


def test_an_unknown_id_with_a_decision_on_disk_is_invalid(harness: Harness) -> None:
    proposal = harness.approved("move", move_request())
    harness.engine = harness.new_engine()
    _error(harness.w, lambda: harness.engine.commit(proposal), "proposal_invalid")
    assert harness.box.writes() == []


@pytest.mark.parametrize(
    ("mono", "wall", "lives"),
    [
        (299, 0, True),
        (300, 0, False),
        (0, 298, True),
        (0, 300, False),
        (0, -59, True),
        (0, -62, False),
    ],
)
def test_a_proposal_ends_on_either_clock_and_after_a_set_back(
    harness: Harness, mono: float, wall: float, lives: bool
) -> None:
    proposal = harness.approved("move", move_request())
    harness.clock.now += mono
    harness.wall.now += wall
    if lives:
        assert harness.engine.commit(proposal).outcome.outcome == "done"
    else:
        _error(harness.w, lambda: harness.engine.commit(proposal), "proposal_invalid")
        assert harness.box.writes() == [] and harness.files() == []


def test_an_expiry_between_the_decision_and_the_pop_counts(
    harness: Harness, monkeypatch: Any
) -> None:
    proposal = harness.approved("move", move_request())
    read = harness.store.read_decision

    def late(proposal_id: str) -> Any:
        harness.clock.now += 300
        return read(proposal_id)

    monkeypatch.setattr(harness.store, "read_decision", late)
    _error(harness.w, lambda: harness.engine.commit(proposal), "proposal_invalid")
    assert harness.box.writes() == []


@pytest.mark.parametrize(("reason", "calls"), [("not_regular", 5), ("io", 5), ("malformed", 1)])
def test_an_unreadable_decision_keeps_the_proposal_open(
    harness: Harness, monkeypatch: Any, reason: Any, calls: int
) -> None:
    proposal = harness.approved("move", move_request())
    seen: list[str] = []

    def broken(proposal_id: str) -> Any:
        seen.append(proposal_id)
        raise ApprovalError(reason)

    with monkeypatch.context() as patch:
        patch.setattr(harness.store, "read_decision", broken)
        _error(harness.w, lambda: harness.engine.commit(proposal), "refused")
    assert len(seen) == calls
    assert harness.engine.commit(proposal).outcome.outcome == "done"


def test_a_decision_being_replaced_is_read_again(harness: Harness, monkeypatch: Any) -> None:
    proposal = harness.approved("move", move_request())
    read = harness.store.read_decision
    seen: list[str] = []

    def flaky(proposal_id: str) -> Any:
        seen.append(proposal_id)
        if len(seen) == 1:
            raise ApprovalError("io")
        return read(proposal_id)

    monkeypatch.setattr(harness.store, "read_decision", flaky)
    assert harness.engine.commit(proposal).outcome.outcome == "done"
    assert len(seen) == 2


class _Gate:
    """Holds a commit inside ``recheck`` until released."""

    def __init__(self, operation: Any) -> None:
        self.inside, self.release = threading.Event(), threading.Event()
        inner = operation.recheck

        def recheck(session: Any, plan: Any) -> None:
            self.inside.set()
            assert self.release.wait(10)
            inner(session, plan)

        operation.recheck = recheck


def _in_thread(harness: Harness, proposal: str) -> tuple[threading.Thread, list[Any]]:
    got: list[Any] = []

    def run() -> None:
        try:
            got.append(harness.engine.commit(proposal))
        except Exception as error:
            got.append(error)

    thread = threading.Thread(target=run)
    thread.start()
    return thread, got


def test_a_busy_account_keeps_the_other_proposal_open(harness: Harness) -> None:
    first = harness.approved("move", move_request((1,)))
    second = harness.approved("move", move_request((2,)))
    gate = _Gate(harness.operations["move"])
    thread, got = _in_thread(harness, first)
    assert gate.inside.wait(10)
    # The same id is already spent; another one only waits for the slot.
    _error(harness.w, lambda: harness.engine.commit(first), "proposal_invalid")
    _error(harness.w, lambda: harness.engine.commit(second), "timeout")
    gate.release.set()
    thread.join(20)
    assert got[0].outcome.outcome == "done"
    assert harness.engine.commit(second).outcome.outcome == "done"


def test_of_two_commits_past_the_decision_only_one_gets_the_proposal(
    harness: Harness, monkeypatch: Any
) -> None:
    proposal = harness.approved("move", move_request())
    barrier = threading.Barrier(2)
    read = harness.store.read_decision
    finished = threading.Event()
    order: list[int] = []

    def together(proposal_id: str) -> Any:
        stored = read(proposal_id)
        if barrier.wait(10):
            # The second one goes on only after the first has released the slot.
            assert finished.wait(10)
        order.append(1)
        return stored

    monkeypatch.setattr(harness.store, "read_decision", together)
    threads = [_in_thread(harness, proposal) for _ in range(2)]
    for thread, _ in threads:
        thread.join(0.2)
    while all(thread.is_alive() for thread, _ in threads):
        threads[0][0].join(0.05)
    finished.set()
    for thread, _ in threads:
        thread.join(20)
    results = [got[0] for _, got in threads]
    errors = [r for r in results if isinstance(r, harness.w.api.WriteError)]
    assert [e.code for e in errors] == ["proposal_invalid"]
    assert len(harness.box.writes()) == 1
    assert harness.connector.logins == 1


def test_started_is_on_disk_before_the_connection_and_a_failure_is_refused(
    harness: Harness, monkeypatch: Any
) -> None:
    proposal = harness.approved("move", move_request())
    seen: list[list[str]] = []
    connect = harness.connector.connect

    def watched(*args: Any, **kwargs: Any) -> Any:
        seen.append(harness.events())
        return connect(*args, **kwargs)

    monkeypatch.setattr(harness.connector, "connect", watched)
    harness.engine.commit(proposal)
    assert seen == [["proposed", "approved", "started"]]

    failing = harness.approved("move", move_request((3,)))
    append = harness.audit.append

    def no_start(record: Any) -> None:
        if record.event == "started":
            raise ApprovalError("io")
        append(record)

    monkeypatch.setattr(harness.audit, "append", no_start)
    opened = harness.box.server.connections
    _error(harness.w, lambda: harness.engine.commit(failing), "refused")
    assert harness.box.server.connections == opened and len(seen) == 1
    _error(harness.w, lambda: harness.engine.commit(failing), "proposal_invalid")


@pytest.mark.parametrize(
    ("where", "error", "code"),
    [
        ("connect", ConnectError("tls_failed"), "tls_failed"),
        ("login", LoginRejected(), "login_rejected"),
        ("connect", RuntimeError("x"), "error"),
    ],
)
def test_connector_failures_pass_unchanged_and_leave_a_result_line(
    harness: Harness, where: str, error: Exception, code: str
) -> None:
    proposal = harness.approved("move", move_request())
    setattr(harness.connector, f"fail_{where}", error)
    with pytest.raises(type(error)) as err:
        harness.engine.commit(proposal)
    assert err.value is error
    last = harness.audit_lines()[-1]
    assert (last["event"], last["outcome"], last["error_code"]) == ("result", "not_done", code)
    assert harness.box.writes() == [] and harness.connector.logins <= 1


@pytest.mark.parametrize("command", ["LOGIN", "STATUS", "SELECT", "UID SEARCH"])
def test_the_deadline_before_the_write_mark_is_timeout(
    harness: Harness, box: Box, command: str
) -> None:
    proposal = harness.approved("move", move_request())
    box.before(command, harness.expire_deadline)
    box.fail(command, "stall")
    _error(harness.w, lambda: harness.engine.commit(proposal), "timeout")
    assert box.writes() == []
    last = harness.audit_lines()[-1]
    assert (last["outcome"], last["error_code"]) == ("not_done", "timeout")


def test_a_deadline_during_connect_shuts_the_connect(harness: Harness, monkeypatch: Any) -> None:
    proposal = harness.approved("move", move_request())
    connect = harness.connector.connect

    def slow(*args: Any, **kwargs: Any) -> Any:
        harness.expire_deadline()
        return connect(*args, **kwargs)

    monkeypatch.setattr(harness.connector, "connect", slow)
    _error(harness.w, lambda: harness.engine.commit(proposal), "timeout")
    assert harness.connector.logins == 0


@pytest.mark.parametrize(("clock", "seconds"), [("clock", 89), ("wall", 90)])
def test_begin_write_refuses_near_the_deadline(
    harness: Harness, box: Box, clock: str, seconds: float
) -> None:
    proposal = harness.approved("move", move_request())

    def later() -> None:
        getattr(harness, clock).now += seconds

    box.before("UID SEARCH", later)
    _error(harness.w, lambda: harness.engine.commit(proposal), "timeout")
    assert box.writes() == []


def test_the_remaining_budget_of_the_caller_bounds_the_commit(harness: Harness) -> None:
    proposal = harness.approved("move", move_request())
    _error(harness.w, lambda: harness.engine.commit(proposal, remaining=lambda: 0), "timeout")
    harness.engine.commit(proposal, remaining=lambda: 40)
    assert harness.timers[-1].interval == 40


@pytest.mark.parametrize("source", ["own", "query"])
def test_not_found_in_recheck_is_state_changed(harness: Harness, source: str) -> None:
    from mailferret.query.errors import QueryError

    error = harness.w.api.WriteError("not_found") if source == "own" else QueryError("not_found")

    def recheck(session: Any, plan: Any) -> None:
        raise error

    harness.operations["move"].recheck = recheck
    harness.engine = harness.new_engine()
    proposal = harness.approved("move", move_request())
    _error(harness.w, lambda: harness.engine.commit(proposal), "state_changed")
    assert harness.audit_lines()[-1]["error_code"] == "state_changed"


def test_nothing_is_sent_between_recheck_and_write(harness: Harness, box: Box) -> None:
    proposal = harness.approved("move", move_request())
    before = box.server.connections
    harness.engine.commit(proposal)
    lines = box.commands(before + 1)
    write = lines.index('UID MOVE 1,2 "Archive"')
    assert lines[write - 1] == "UID SEARCH UID 1,2"


def test_attributes_advertised_only_after_login_are_asked_for(harness: Harness, box: Box) -> None:
    proposal = harness.approved("move", move_request())
    box.server.capabilities.remove("SPECIAL-USE")
    box.folders["Archive"].special = ("\\All",)
    box.before("LOGIN", lambda: box.server.capabilities.append("SPECIAL-USE"))
    _error(harness.w, lambda: harness.engine.commit(proposal), "refused")
    assert box.writes() == []


@pytest.mark.parametrize("command", ["LOGIN", "LIST", "STATUS", "SELECT"])
def test_a_drop_before_the_write_mark_is_not_re_opened(
    harness: Harness, box: Box, command: str
) -> None:
    proposal = harness.approved("move", move_request())
    before = box.server.connections
    box.fail(command, "drop_before")
    with pytest.raises(ConnectionDropped):
        harness.engine.commit(proposal)
    assert box.pending(command) == 0
    assert box.server.connections == before + 1
    assert harness.connector.logins == 1
    assert [line.split(" ")[0] for line in box.commands(before + 1)].count("LOGIN") == 1
    assert box.writes() == []


def test_the_deadline_timer_runs_while_connecting(harness: Harness, monkeypatch: Any) -> None:
    proposal = harness.approved("move", move_request())
    connect = harness.connector.connect
    started: list[bool] = []

    def watched(*args: Any, **kwargs: Any) -> Any:
        started.append(harness.timers[-1].started)
        return connect(*args, **kwargs)

    monkeypatch.setattr(harness.connector, "connect", watched)
    harness.engine.commit(proposal)
    assert started == [True]


def test_the_deadline_cuts_a_blocked_connect(harness: Harness, monkeypatch: Any) -> None:
    proposal = harness.approved("move", move_request())
    with socket.create_server(("127.0.0.1", 0)) as silent:
        silent.settimeout(10)
        monkeypatch.setattr(harness.box.server, "port", silent.getsockname()[1])
        thread, got = _in_thread(harness, proposal)
        peer, _ = silent.accept()
        with peer:
            peer.settimeout(10)
            # The client's handshake has begun, so its socket is with the handle.
            assert peer.recv(1)
            harness.expire_deadline()
            thread.join(5)
            assert not thread.is_alive()
    assert got[0].code == "timeout"


def test_a_deadline_between_the_connect_and_the_login_sends_no_login(
    harness: Harness, monkeypatch: Any
) -> None:
    proposal = harness.approved("move", move_request())
    connect = harness.connector.connect

    def late(*args: Any, **kwargs: Any) -> Any:
        session = connect(*args, **kwargs)
        harness.expire_deadline()
        return session

    monkeypatch.setattr(harness.connector, "connect", late)
    _error(harness.w, lambda: harness.engine.commit(proposal), "timeout")
    assert harness.connector.logins == 0


def test_a_folder_gone_before_the_commit_is_state_changed(harness: Harness, box: Box) -> None:
    proposal = harness.approved("move", move_request())
    del box.folders["Archive"]
    _error(harness.w, lambda: harness.engine.commit(proposal), "state_changed")
    assert box.writes() == []


def test_close_ends_expired_proposals(harness: Harness) -> None:
    harness.approved("move", move_request())
    harness.clock.now += 300
    harness.engine.close()
    assert harness.files() == []
    assert sorted(harness.events()) == ["approved", "expired", "proposed"]


@pytest.mark.parametrize(
    ("code", "answer"),
    [("refused", "refused"), ("state_changed", "state_changed"), ("not_found", "state_changed")],
)
def test_a_code_the_recheck_raises(harness: Harness, code: str, answer: str) -> None:
    def recheck(session: Any, plan: Any) -> None:
        raise harness.w.api.WriteError(code)

    proposal = harness.approved("move", move_request())
    harness.operations["move"].recheck = recheck
    _error(harness.w, lambda: harness.engine.commit(proposal), answer)
    assert harness.box.writes() == []


@pytest.mark.parametrize("change", ["uidvalidity", "missing_uid", "target", "capability"])
def test_a_changed_bound_fact_is_state_changed_without_a_write(
    harness: Harness, box: Box, change: str
) -> None:
    proposal = harness.approved("move", move_request())
    match change:
        case "uidvalidity":
            box.folders["INBOX"].uidvalidity += 100
        case "missing_uid":
            del box.folders["INBOX"].messages[2]
        case "target":
            box.recreate("Archive")
        case "capability":
            box.server.capabilities.remove("MOVE")
    _error(harness.w, lambda: harness.engine.commit(proposal), "state_changed")
    assert box.writes() == []


def test_a_read_only_source_is_refused(harness: Harness, box: Box) -> None:
    proposal = harness.approved("move", move_request())
    box.read_only.add("INBOX")
    _error(harness.w, lambda: harness.engine.commit(proposal), "refused")
    assert box.writes() == []


def test_the_connector_gets_the_wall_time_of_the_first_step(
    harness: Harness, monkeypatch: Any
) -> None:
    """L-13 after a suspend: a time read later would hide the time already passed."""
    proposal_id = harness.approved("move", move_request())
    begun = harness.wall.now
    seen: list[float] = []
    connect = harness.connector.connect
    append = harness.audit.append

    def late_append(record: Any) -> None:
        harness.wall.now += 3
        append(record)

    def spy(scope: Any, handle: Any, *, deadline: float, started: float) -> Any:
        seen.append(started)
        return connect(scope, handle, deadline=deadline, started=started)

    monkeypatch.setattr(harness.audit, "append", late_append)
    monkeypatch.setattr(harness.connector, "connect", spy)
    harness.engine.commit(proposal_id)
    assert harness.wall.now > begun
    assert seen == [begun]
