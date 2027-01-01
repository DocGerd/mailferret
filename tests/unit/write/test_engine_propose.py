"""Proposals: limits, the document and what is refused before and after the plan (T-25, T-26,
T-29).
"""

from __future__ import annotations

import dataclasses
import os
import threading
from typing import Any

import pytest

from mailferret.approval import ApprovalError
from mailferret.limits import (
    MAX_CREATE_FOLDER_LEVELS,
    MAX_FOLDER_NAME_BYTES,
    MAX_OPEN_PROPOSALS,
    MAX_PREVIEW_FIELD_CHARS,
    MAX_PROPOSALS_PER_MINUTE,
    PROPOSAL_LIFETIME_SECONDS,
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


def test_the_engine_registers_every_operation(w: Any) -> None:
    assert set(w.engine.OPERATIONS) == {
        "move",
        "trash",
        "create_folder",
        "delete_folder",
        "rename_folder",
    }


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


def test_a_plan_in_progress_holds_an_open_place(harness: Harness) -> None:
    for index in range(MAX_OPEN_PROPOSALS - 1):
        if index % MAX_PROPOSALS_PER_MINUTE == 0:
            harness.clock.now += 60
        harness.propose("move", move_request())
    harness.clock.now += 60
    inside, release = threading.Event(), threading.Event()
    operation = harness.operations["move"]
    plan = operation.plan

    def held(*args: Any) -> Any:
        if not inside.is_set():
            inside.set()
            assert release.wait(10)
        return plan(*args)

    operation.plan = held
    thread = threading.Thread(target=lambda: harness.propose("move", move_request()))
    thread.start()
    try:
        assert inside.wait(10)
        _error(harness, lambda: harness.propose("move", move_request()), "limit_exceeded", "L-97")
    finally:
        release.set()
        thread.join(20)


def test_every_proposal_removes_old_files(harness: Harness) -> None:
    directory = harness.directory / "approvals"
    harness.propose("move", move_request())
    old, young = (directory / f"{digit * 16}.proposal.json" for digit in "ab")
    for path in (old, young):
        path.write_text("{}")
    past = harness.wall.now - PROPOSAL_LIFETIME_SECONDS * 2
    os.utime(old, (past, past))
    harness.propose("move", move_request())
    assert not old.exists() and young.exists()


def test_a_policy_under_another_account_is_refused(harness: Harness) -> None:
    with pytest.raises(ValueError, match="another account"):
        harness.w.engine.Engine(
            {"other": (harness.policy, harness.connector)}, harness.store, harness.audit
        )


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
    [
        "x" * (MAX_FOLDER_NAME_BYTES + 1),
        "&" * (MAX_FOLDER_NAME_BYTES // 2 + 1),
        "\u6587" * 380,
    ],
    ids=["ascii", "wire", "utf8"],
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
        # The plan says ``move``.
        grammar.WriteScope.copy_delete("INBOX", "Archive", [1, 2], target_uidvalidity=1),
        grammar.WriteScope.delete("Old"),
        None,
    ):
        operation.scope = lambda plan, made=scope: made
        _error(harness, lambda: harness.propose("move", move_request()), "refused")
    _nothing_left(harness)


def test_the_utf8_case_passes_in_wire_form(w: Any) -> None:
    name = "\u6587" * 380
    assert len(w.grammar.wire_name(name)) <= MAX_FOLDER_NAME_BYTES < len(name.encode())


@pytest.mark.parametrize(
    ("operation", "changes"),
    [
        ("move", {"method": None}),
        ("create_folder", {"method": "move"}),
        ("create_folder", {"count": 1}),
        ("create_folder", {"uids": (1,)}),
        ("create_folder", {"messages": "one"}),
        ("delete_folder", {"method": "move"}),
        ("delete_folder", {"count": 1}),
        ("delete_folder", {"uids": (1,)}),
        ("delete_folder", {"messages": "one"}),
    ],
)
def test_a_plan_that_says_other_than_its_commands_is_refused(
    harness: Harness, operation: str, changes: dict[str, Any]
) -> None:
    if changes.get("messages") == "one":
        changes = {"messages": (harness.w.api.PreviewMessage(1),)}
    made = harness.operations[operation]
    plan = made.plan
    made.plan = lambda *args: dataclasses.replace(plan(*args), **changes)
    request = {"move": move_request(), "create_folder": ["a", "a/b"], "delete_folder": "Old"}
    _error(harness, lambda: harness.propose(operation, request[operation]), "refused")
    _nothing_left(harness)


@pytest.mark.parametrize(
    ("operation", "shape", "names"),
    [
        ("create_folder", "create", ["a", "a/c"]),
        ("create_folder", "create", ["a"]),
        ("create_folder", "delete", "a"),
        ("delete_folder", "delete", "Archive"),
        ("delete_folder", "create", ["Old"]),
    ],
)
def test_a_folder_scope_that_is_not_the_plan_is_refused(
    harness: Harness, operation: str, shape: str, names: Any
) -> None:
    scope = getattr(harness.w.grammar.WriteScope, shape)(names)
    harness.operations[operation].scope = lambda plan: scope
    request = {"create_folder": ["a", "a/b"], "delete_folder": "Old"}[operation]
    _error(harness, lambda: harness.propose(operation, request), "refused")
    _nothing_left(harness)


@pytest.mark.parametrize(
    ("documented", "sent"), [("sent", None), (None, "sent"), ("sent", "drafts")]
)
def test_a_plan_and_a_scope_that_disagree_on_the_special_use_are_refused(
    harness: Harness, documented: str | None, sent: str | None
) -> None:
    made = harness.operations["create_folder"]
    plan = made.plan

    def planned(*args: Any) -> Any:
        found = plan(*args)
        marked = dataclasses.replace(found.folders[0], special_use=documented)
        return dataclasses.replace(found, folders=(marked,))

    made.plan = planned
    scope = harness.w.grammar.WriteScope.create(["a"], sent)
    made.scope = lambda plan: scope
    _error(harness, lambda: harness.propose("create_folder", ["a"]), "refused")
    _nothing_left(harness)


@pytest.mark.parametrize("operation", ["move", "delete_folder"])
def test_a_special_use_on_another_operation_is_refused(harness: Harness, operation: str) -> None:
    made = harness.operations[operation]
    plan = made.plan

    def planned(*args: Any) -> Any:
        found = plan(*args)
        marked = dataclasses.replace(found.folders[-1], special_use="sent")
        return dataclasses.replace(found, folders=(*found.folders[:-1], marked))

    made.plan = planned
    request = move_request() if operation == "move" else "Old"
    _error(harness, lambda: harness.propose(operation, request), "refused")
    _nothing_left(harness)


def test_a_view_made_under_another_policy_is_refused(harness: Harness) -> None:
    other = dataclasses.replace(harness.policy, max_messages=1)
    operation = harness.operations["move"]
    plan = operation.plan

    def altered(*args: Any) -> Any:
        made = plan(*args)
        view = harness.w.folders.FolderView(
            tuple(made.view.entries.values()), made.view.namespaces, other
        )
        return dataclasses.replace(made, view=view)

    operation.plan = altered
    _error(harness, lambda: harness.propose("move", move_request()), "refused")
    _nothing_left(harness)


def test_the_engine_cleans_the_strings_of_every_operation(harness: Harness) -> None:
    # Line breaks and terminal controls, then what only hides or reorders text.
    raw = "a\r\nb\x1b\x85c\x9b\u2028d\u202ee\u200bf"
    shown = "a  b  c  def"
    _changed(
        harness,
        messages=tuple(harness.w.api.PreviewMessage(uid, raw, 1, raw, raw) for uid in (1, 2)),
    )
    proposed = harness.propose("move", move_request())
    stored = harness.store.read_proposal(proposed.proposal_id)
    assert stored is not None
    documented: Any = stored.proposal.preview["messages"]
    assert [(m["date"], m["subject"], m["sender"]) for m in documented] == [(shown,) * 3] * 2
    assert [(m.date, m.subject, m.sender) for m in proposed.messages] == [(shown,) * 3] * 2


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


def test_a_folder_of_a_role_the_operation_does_not_have_is_refused(harness: Harness) -> None:
    create = harness.operations["create_folder"]
    inner = create.plan

    def stray(*args: Any) -> Any:
        plan = inner(*args)
        extra = harness.w.api.FolderRef("target", "Archive")
        return dataclasses.replace(plan, folders=(*plan.folders, extra))

    create.plan = stray
    # The commands name only what is to be created, so the other checks of the plan pass.
    create.scope = lambda plan: harness.w.grammar.WriteScope.create(
        [f.name for f in plan.folders if f.role == "create"]
    )
    _error(harness, lambda: harness.propose("create_folder", ("New",)), "refused")
    _nothing_left(harness)
