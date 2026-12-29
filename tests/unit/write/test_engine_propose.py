"""Proposals: limits, the document and what is refused before and after the plan (T-25, T-26,
T-29).
"""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest

from mailferret.approval import ApprovalError
from mailferret.limits import (
    MAX_CREATE_FOLDER_LEVELS,
    MAX_FOLDER_NAME_BYTES,
    MAX_OPEN_PROPOSALS,
    MAX_PREVIEW_FIELD_CHARS,
    MAX_PROPOSALS_PER_MINUTE,
)
from tests.support.write_boxes import Box, Harness, Message
from tests.unit.write.fakes import move_request


def _error(harness: Harness, call: Any, code: str, limit: str | None = None) -> None:
    with pytest.raises(harness.w.api.WriteError) as err:
        call()
    assert (err.value.code, err.value.limit) == (code, limit)


def _nothing_left(harness: Harness) -> None:
    assert harness.files() == []
    assert "proposed" not in harness.events()


@pytest.mark.parametrize(
    ("account", "operation"), [("other", "move"), ("work", "trash"), ("work", "rename")]
)
def test_an_operation_that_is_not_enabled_sends_nothing(
    harness: Harness, account: str, operation: str
) -> None:
    _error(harness, lambda: harness.propose(operation, account=account), "refused")
    assert harness.box.server.connections == 0


def test_every_stub_refuses(w: Any, box: Box, tmp_path: Any) -> None:
    for name, operation in w.engine.OPERATIONS.items():
        if getattr(getattr(w, name), "STUB", False):
            harness = Harness(w, box, tmp_path, operations={name: operation})
            _error(harness, lambda h=harness, n=name: h.propose(n), "refused")
    assert set(w.engine.OPERATIONS) == {"move", "trash", "create_folder", "delete_folder"}


def test_the_rate_limit(harness: Harness) -> None:
    for _ in range(MAX_PROPOSALS_PER_MINUTE):
        harness.propose("move", move_request())
    opened = harness.box.server.connections
    _error(harness, lambda: harness.propose("move", move_request()), "limit_exceeded", "L-96")
    assert harness.box.server.connections == opened
    harness.clock.now += 60
    harness.propose("move", move_request())


def test_the_open_limit_and_that_expiry_frees_it(harness: Harness) -> None:
    for index in range(MAX_OPEN_PROPOSALS):
        if index % MAX_PROPOSALS_PER_MINUTE == 0:
            harness.clock.now += 60
        harness.propose("move", move_request())
    harness.clock.now += 60
    opened = harness.box.server.connections
    _error(harness, lambda: harness.propose("move", move_request()), "limit_exceeded", "L-97")
    assert harness.box.server.connections == opened
    harness.clock.now += 300
    harness.propose("move", move_request())
    assert harness.events().count("expired") == MAX_OPEN_PROPOSALS


def test_a_failed_plan_gives_back_its_place(harness: Harness) -> None:
    for _ in range(MAX_PROPOSALS_PER_MINUTE + MAX_OPEN_PROPOSALS):
        _error(harness, lambda: harness.propose("move", move_request(target="No")), "not_found")
    harness.propose("move", move_request())


def _changed(harness: Harness, **changes: Any) -> None:
    """Make the move operation's plan carry ``changes``."""
    operation = harness.operations["move"]
    plan = type(operation).plan

    def altered(*args: Any) -> Any:
        return dataclasses.replace(plan(operation, *args), **changes)

    operation.plan = altered


def test_more_than_the_configured_messages_is_refused(w: Any, box: Box, tmp_path: Any) -> None:
    from tests.unit.write.fakes import operations

    harness = Harness(w, box, tmp_path, operations=operations(w), max_messages=2)
    _error(
        harness,
        lambda: harness.propose("move", move_request((1, 2, 3))),
        "limit_exceeded",
        "L-94",
    )
    _nothing_left(harness)
    harness.propose("move", move_request((1, 2)))


@pytest.mark.parametrize(
    "name",
    ["x" * (MAX_FOLDER_NAME_BYTES + 1), "&" * (MAX_FOLDER_NAME_BYTES // 2 + 1)],
    ids=["utf8", "wire"],
)
def test_an_over_long_name_is_a_limit_before_any_audit_record(harness: Harness, name: str) -> None:
    _error(harness, lambda: harness.propose("create_folder", [name]), "limit_exceeded", "L-41")
    _nothing_left(harness)
    assert harness.audit_lines() == []


@pytest.mark.parametrize(
    "changes",
    [
        {"count": 1},
        {"uids": (1,), "count": 1},
        {"folders": ()},
        {"messages": ()},
        {"method": "UID MOVE"},
        {"facts": {"Bad": 1}},
        {"facts": {"messages": []}},
        {"facts": {"a": {"B": 1}}},
        {"facts": {"a": float("nan")}},
        {"facts": {"a": (1,)}},
        {"facts": {"a": [[[[[[[[1]]]]]]]]}},
        {"policy": None},
        {"view": None},
    ],
)
def test_a_plan_that_could_not_be_approved_is_refused(
    harness: Harness, changes: dict[str, Any]
) -> None:
    _changed(harness, **changes)
    _error(harness, lambda: harness.propose("move", move_request()), "refused")
    _nothing_left(harness)


def test_the_deepest_allowed_facts_pass(harness: Harness) -> None:
    _changed(harness, facts={"a": [[[[[[[1]]]]]]]})
    harness.propose("move", move_request())


def test_a_scope_that_is_not_the_plan_is_refused(harness: Harness) -> None:
    operation = harness.operations["move"]
    grammar = harness.w.grammar
    for scope in (
        grammar.WriteScope.move("INBOX", "Trash", [1, 2], target_uidvalidity=1),
        grammar.WriteScope.move("Old", "Archive", [1, 2], target_uidvalidity=1),
        grammar.WriteScope.move("INBOX", "Archive", [1, 3], target_uidvalidity=1),
        grammar.WriteScope.delete("Old"),
        None,
    ):
        operation.scope = lambda plan, made=scope: made
        _error(harness, lambda: harness.propose("move", move_request()), "refused")
    _nothing_left(harness)


def test_the_document_has_the_shape_approve_reads(harness: Harness, box: Box) -> None:
    box.folders["INBOX"].messages[1] = Message(
        subject="a\r\nApprove? [y/N] \x1b[31m\u202e" + "s" * 500, sender="x@example.com"
    )
    proposed = harness.propose("move", move_request())
    stored = harness.store.read_proposal(proposed.proposal_id)
    assert stored is not None
    document = stored.proposal
    assert (document.operation, document.account) == ("move", "work")
    assert document.targets == {
        "folders": [{"role": "source", "name": "INBOX"}, {"role": "target", "name": "Archive"}],
        "count": 2,
    }
    assert set(document.preview) == {"messages", "notes", "method", "uidvalidity"}
    messages = document.preview["messages"]
    assert isinstance(messages, list)
    first = messages[0]
    assert isinstance(first, dict)
    assert set(first) == {"uid", "date", "size", "subject", "sender"}
    subject = first["subject"]
    assert isinstance(subject, str)
    assert len(subject) == MAX_PREVIEW_FIELD_CHARS and subject.endswith("\u2026")
    assert not any(c in subject for c in "\r\n\x1b\u202e")
    assert proposed.messages[0].subject == subject
    assert proposed.expires_in_seconds == 300
    assert (document.expires_at - document.created_at).total_seconds() == 300
    assert harness.events() == ["proposed"]
    assert harness.audit_lines()[0]["folders"] == ["INBOX", "Archive"]
    assert subject[:5] not in str(harness.audit_lines())


def test_a_preview_over_the_file_limit_is_a_limit(harness: Harness) -> None:
    _changed(harness, facts={"big": "x" * 600_000})
    _error(harness, lambda: harness.propose("move", move_request()), "limit_exceeded", "L-98")
    _nothing_left(harness)


@pytest.mark.parametrize("failing", ["audit", "store"])
def test_a_failed_write_is_refused_and_leaves_no_file(
    harness: Harness, monkeypatch: Any, failing: str
) -> None:
    def broken(*_: Any) -> Any:
        raise ApprovalError("io")

    if failing == "audit":
        monkeypatch.setattr(harness.audit, "append", broken)
    else:
        monkeypatch.setattr(harness.store, "write_proposal", broken)
    _error(harness, lambda: harness.propose("move", move_request()), "refused")
    assert harness.files() == []
    assert harness.box.writes() == []


def test_the_plan_runs_on_the_read_session_and_may_run_again(harness: Harness) -> None:
    read = harness.read

    def twice(work: Any) -> Any:
        read(work)
        return read(work)

    harness.read = twice  # type: ignore[method-assign]
    harness.propose("move", move_request())
    assert harness.events() == ["proposed"]
    assert not any(line.startswith("SELECT") for line in harness.box.commands())


def test_more_levels_than_the_limit(harness: Harness) -> None:
    levels = ["/".join("a" * depth) for depth in range(1, MAX_CREATE_FOLDER_LEVELS + 2)]
    _error(harness, lambda: harness.propose("create_folder", levels), "limit_exceeded", "L-100")
    _nothing_left(harness)


@pytest.mark.parametrize(
    "code", ["invalid_input", "limit_exceeded", "not_found", "refused", "state_changed"]
)
def test_a_code_the_plan_raises_passes_unchanged(harness: Harness, code: str) -> None:
    def plan(*_: Any) -> Any:
        raise harness.w.api.WriteError(code)

    harness.operations["move"].plan = plan
    _error(harness, lambda: harness.propose("move", move_request()), code)
    _nothing_left(harness)
