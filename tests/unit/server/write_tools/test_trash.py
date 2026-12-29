"""``propose_trash_messages`` through the real tool and operation (A§2.5.3; T-14, T-33)."""

from __future__ import annotations

from typing import Any

import pytest
from mcp.types import CallToolResult

from tests.support.write_boxes import Box
from tests.unit.server.write_tools.conftest import Make, arguments, text_of

TOOL = "propose_trash_messages"


def _data(result: CallToolResult) -> dict[str, Any]:
    assert not result.is_error, text_of(result)
    assert result.structured_content is not None
    return result.structured_content


@pytest.mark.parametrize(
    ("configured", "target", "found_by"), [(None, "Trash", "server"), ("Old", "Old", "config")]
)
def test_propose_and_commit(
    make: Make, box: Box, configured: str | None, target: str, found_by: str
) -> None:
    write = {} if configured is None else {"trash_folder": configured}
    server = make({"work": ["trash"]}, stubs=True, write={"work": write})
    proposed = _data(server.propose("trash"))
    assert proposed["facts"]["found_by"]["text"] == found_by
    assert [f["name"]["text"] for f in proposed["folders"]] == ["INBOX", target]
    assert box.writes() == []
    server.decide(proposed["proposal_id"])
    assert _data(server.commit(proposed["proposal_id"]))["outcome"] == "done"
    assert box.writes() == [f'UID MOVE 1,2 "{target}"']


@pytest.mark.parametrize("kind", ["not_a_ref", "another_account"])
def test_bad_refs_reach_no_server(make: Make, box: Box, kind: str) -> None:
    """T-14."""
    server = make({"work": ["trash"], "other": ["trash"]}, stubs=True)
    refs = arguments(box, "trash", "other" if kind == "another_account" else "work")
    if kind == "not_a_ref":
        refs["message_refs"].append("INBOX:1")
    result = server.call(TOOL, {**refs, "account": "work"})
    assert result.is_error and text_of(result).startswith("[invalid_input] "), text_of(result)
    assert box.commands() == []


@pytest.mark.parametrize("target", ["Old", "Trash"], ids=["configured", "marked"])
def test_move_refuses_a_trash_folder_as_target(make: Make, box: Box, target: str) -> None:
    server = make({"work": ["move"]}, stubs=True, write={"work": {"trash_folder": "Old"}})
    args = arguments(box, "move") | {"target_folder": target}
    result = server.call("propose_move_messages", args)
    assert result.is_error and text_of(result).startswith("[refused] "), text_of(result)
    assert "Trash folder" in text_of(result)
    assert box.writes() == []
