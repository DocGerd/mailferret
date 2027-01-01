"""The engine's check of a rename plan against its scope, and `L-104` (T-29, T-35)."""

from __future__ import annotations

import dataclasses
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mailferret.cli.approve import render
from mailferret.limits import MAX_FOLDER_NAME_BYTES
from tests.support.write_boxes import Box, Harness
from tests.unit.write.fakes import operations

_REQUEST = ("Work", "Job")


def _harness(w: SimpleNamespace, box: Box, tmp_path: Path, **policy: Any) -> Harness:
    for name in ("Work", "Work/a", "Work/a/b", "Work2", "Work.a"):
        box.add(name)
    box.subscribed.update({"Work", "Work/a", "Work2"})
    return Harness(w, box, tmp_path, operations=operations(w), **policy)


def _altered(harness: Harness, change: Any) -> list[bool]:
    operation = harness.operations["rename_folder"]
    plan = type(operation).plan
    ran: list[bool] = []

    def altered(*args: Any) -> Any:
        ran.append(True)
        return change(plan(operation, *args))

    operation.plan = altered
    return ran


def _refused(harness: Harness, code: str = "refused", limit: str | None = None) -> None:
    with pytest.raises(harness.w.api.WriteError) as err:
        harness.propose("rename_folder", _REQUEST)
    assert (err.value.code, err.value.limit) == (code, limit)
    assert harness.files() == []
    assert "proposed" not in harness.events()
    assert harness.box.writes() == []


def _with_folders(plan: Any, folders: Any, **changes: Any) -> Any:
    return dataclasses.replace(plan, folders=tuple(folders), count=len(folders), **changes)


def _extra(name: str) -> Any:
    def change(plan: Any) -> Any:
        ref = dataclasses.replace(plan.folders[0], name=name, new_name="Job" + name[4:])
        return _with_folders(plan, (*plan.folders, ref))

    return change


def _new_name(index: int, new_name: str | None) -> Any:
    def change(plan: Any) -> Any:
        refs = list(plan.folders)
        refs[index] = dataclasses.replace(refs[index], new_name=new_name)
        return _with_folders(plan, refs)

    return change


def _target(target: str, **changes: Any) -> Any:
    def change(plan: Any) -> Any:
        refs = [dataclasses.replace(f, new_name=target + f.name[4:]) for f in plan.folders]
        return _with_folders(plan, refs, **changes)

    return change


def _without_entry(plan: Any) -> Any:
    del plan.view.entries["Work"]
    return plan


def _without_delimiter(plan: Any) -> Any:
    entry = plan.view.entries["Work"]
    plan.view.entries["Work"] = dataclasses.replace(entry, delimiter=None)
    return plan


CHANGES = {
    "sibling_with_the_prefix": _extra("Work2"),
    "other_delimiter": _extra("Work.a"),
    "repeated": lambda p: _with_folders(p, (*p.folders, p.folders[-1])),
    "child_omitted": lambda p: _with_folders(p, p.folders[:-1]),
    "source_not_first": lambda p: _with_folders(p, p.folders[::-1]),
    "equal_names": _target("Work"),
    "wrong_child_name": _new_name(1, "Job/x"),
    "target_below_source": _target("Work/x", method="new_parent"),
    "missing_new_name": _new_name(1, None),
    "empty_new_name": _new_name(0, ""),
    "new_parent_called_in_place": _target("Old/Job"),
    "in_place_called_new_parent": lambda p: dataclasses.replace(p, method="new_parent"),
    "no_method": lambda p: dataclasses.replace(p, method=None),
    "count": lambda p: dataclasses.replace(p, count=1),
    "uidvalidity": lambda p: dataclasses.replace(p, uidvalidity=7),
    "uids": lambda p: dataclasses.replace(p, uids=(1,)),
    "messages": lambda p: dataclasses.replace(p, messages=(object(),)),
    "source_not_listed": lambda p: _without_entry(p),
    "no_delimiter": lambda p: _without_delimiter(p),
    "sibling_subscribed": lambda p: dataclasses.replace(p, subscribed=("Work2",)),
    "special_use": lambda p: _with_folders(
        p, (dataclasses.replace(p.folders[0], special_use="sent"), *p.folders[1:])
    ),
}


@pytest.mark.parametrize("case", CHANGES)
def test_a_plan_that_does_not_match_its_commands_is_refused(
    w: SimpleNamespace, box: Box, tmp_path: Path, case: str
) -> None:
    harness = _harness(w, box, tmp_path)
    ran = _altered(harness, CHANGES[case])
    _refused(harness)
    assert ran


SCOPES = {
    "another_source": lambda s: s.rename("Work/a", "Job"),
    "another_target": lambda s: s.rename("Work", "Other"),
    "not_a_rename": lambda s: s.delete("Work"),
}


@pytest.mark.parametrize("case", SCOPES)
def test_commands_that_differ_from_the_folders_are_refused(
    w: SimpleNamespace, box: Box, tmp_path: Path, case: str
) -> None:
    harness = _harness(w, box, tmp_path)
    ran: list[bool] = []

    def scope(plan: Any) -> Any:
        ran.append(True)
        return SCOPES[case](w.grammar.WriteScope)

    harness.operations["rename_folder"].scope = scope
    _refused(harness)
    assert ran


def test_a_new_name_on_another_operation_is_refused(
    w: SimpleNamespace, box: Box, tmp_path: Path
) -> None:
    harness = _harness(w, box, tmp_path)
    operation = harness.operations["delete_folder"]
    plan = type(operation).plan

    def altered(*args: Any) -> Any:
        made = plan(operation, *args)
        return dataclasses.replace(
            made, folders=(dataclasses.replace(made.folders[0], new_name="New"),)
        )

    operation.plan = altered
    with pytest.raises(w.api.WriteError) as err:
        harness.propose("delete_folder", "Old")
    assert err.value.code == "refused"
    assert harness.files() == []


def test_more_folders_than_the_policy_allows_is_refused_by_the_engine(
    w: SimpleNamespace, box: Box, tmp_path: Path
) -> None:
    harness = _harness(w, box, tmp_path, max_rename_folders=2)
    wide = dataclasses.replace(harness.policy, max_rename_folders=25)
    operation = harness.operations["rename_folder"]
    plan = type(operation).plan

    def altered(session: Any, request: Any, policy: Any, deadline: Any) -> Any:
        # The operation counts too: a wider policy lets the engine's own check answer.
        made = plan(operation, session, request, wide, deadline)
        view = w.folders.load_view(session, policy)
        return dataclasses.replace(made, policy=policy, view=view)

    operation.plan = altered
    _refused(harness, "limit_exceeded", "L-104")


def test_an_over_long_new_name_is_refused(w: SimpleNamespace, box: Box, tmp_path: Path) -> None:
    harness = _harness(w, box, tmp_path)
    _altered(harness, _target("x" * MAX_FOLDER_NAME_BYTES))
    _refused(harness, "limit_exceeded", "L-41")


def test_a_rename_at_the_cap_is_proposed_and_committed(
    w: SimpleNamespace, box: Box, tmp_path: Path
) -> None:
    harness = _harness(w, box, tmp_path, max_rename_folders=3)
    proposal_id = harness.approved("rename_folder", _REQUEST)
    stored = harness.store.read_proposal(proposal_id)
    assert stored is not None
    assert stored.proposal.targets == {
        "folders": [
            {"role": "rename", "name": "Work", "new_name": "Job"},
            {"role": "rename", "name": "Work/a", "new_name": "Job/a"},
            {"role": "rename", "name": "Work/a/b", "new_name": "Job/a/b"},
        ],
        "count": 3,
    }
    assert stored.proposal.preview["method"] == "in_place"
    assert "uidvalidity" not in stored.proposal.preview
    lines, summary = render(stored.proposal, "utf-8")
    shown = "\n".join(lines)
    assert all(name in shown for name in ('"Job"', '"Job/a"', '"Job/a/b"'))
    assert '"Job"' in summary and "in_place" in summary

    done = harness.engine.commit(proposal_id)

    assert done.outcome.outcome == "done"
    assert box.writes() == [
        'RENAME "Work" "Job"',
        'SUBSCRIBE "Job"',
        'SUBSCRIBE "Job/a"',
        'UNSUBSCRIBE "Work"',
        'UNSUBSCRIBE "Work/a"',
    ]
    lines_written = harness.audit_lines()
    assert {line["event"] for line in lines_written} == {
        "proposed",
        "approved",
        "started",
        "result",
    }
    assert {line["target"] for line in lines_written} == {"Job"}
