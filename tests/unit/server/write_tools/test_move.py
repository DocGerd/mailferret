"""``propose_move_messages`` through the real tool and operation (A§2.5.3; T-14, L-94, L-99)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from mcp.types import CallToolResult

from mailferret.server.refs import MessageRef, decode_ref, encode_ref
from tests.support.write_boxes import Box
from tests.unit.server.write_tools.conftest import Make, Server, text_of

TOOL = "propose_move_messages"


@pytest.fixture
def server(make: Make, box: Box) -> Server:
    """The real operations; ``work`` allows three messages."""
    for uid, message in box.folders["INBOX"].messages.items():
        message.subject = f"s{uid}"
    return make(
        {"work": ["move"], "other": ["move"]},
        stubs=True,
        write={"work": {"max_messages": 3}},
    )


def _ref(box: Box, uid: int, folder: str = "INBOX", account: str = "work", shift: int = 0) -> str:
    validity = box.folders[folder].uidvalidity + shift
    return encode_ref(MessageRef(account, folder, validity, uid))


def _propose(server: Server, refs: list[str], target: str = "Archive") -> CallToolResult:
    return server.call(TOOL, {"account": "work", "message_refs": refs, "target_folder": target})


def _data(result: CallToolResult) -> dict[str, Any]:
    assert not result.is_error, text_of(result)
    assert result.structured_content is not None
    return result.structured_content


@pytest.mark.parametrize("fallback", [False, True], ids=["move", "copy"])
def test_refs_in_approval_and_new_refs_out(
    w: SimpleNamespace, server: Server, box: Box, fallback: bool
) -> None:
    if fallback:
        box.server.capabilities.remove("MOVE")
    proposed = _data(_propose(server, [_ref(box, 1), _ref(box, 2)]))
    assert proposed["method"] == ("copy_delete" if fallback else "move")
    assert [(m["uid"], m["subject"]["text"]) for m in proposed["messages"]] == [
        (1, "s1"),
        (2, "s2"),
    ]
    assert box.writes() == []
    server.decide(proposed["proposal_id"])
    done = _data(server.commit(proposed["proposal_id"]))
    assert done["outcome"] == "done"
    assert [(m["uid"], m["state"], m["new_uid"]) for m in done["messages"]] == [
        (1, "moved", 1),
        (2, "moved", 2),
    ]
    refs = [m["message_ref"] for m in done["messages"]]
    assert [decode_ref(ref).folder for ref in refs] == ["Archive", "Archive"]
    # The new refs are usable as they are.
    back = _data(_propose(server, refs, "INBOX"))
    server.decide(back["proposal_id"])
    assert _data(server.commit(back["proposal_id"]))["outcome"] == "done"
    assert sorted(m.subject for m in box.folders["INBOX"].messages.values()) == ["s1", "s2", "s3"]


def test_a_long_subject_is_cut_in_the_preview(server: Server, box: Box) -> None:
    """L-99."""
    box.folders["INBOX"].messages[1].subject = "x" * 500
    shown = _data(_propose(server, [_ref(box, 1)]))["messages"][0]["subject"]["text"]
    assert len(shown) == 120


def _refused(server: Server, box: Box, refs: list[str], code: str) -> str:
    before = box.server.connections
    result = _propose(server, refs)
    assert result.is_error
    text = text_of(result)
    assert text.startswith(f"[{code}] "), text
    assert box.server.connections == before
    assert box.commands() == []
    return text


FOREIGN = {
    "another_account": lambda box: [_ref(box, 1), _ref(box, 2, account="other")],
    "only_another_account": lambda box: [_ref(box, 1, account="other")],
    "two_folders": lambda box: [_ref(box, 1), _ref(box, 2, "Old")],
    "two_uidvalidities": lambda box: [_ref(box, 1), _ref(box, 2, shift=1)],
    "one_twice": lambda box: [_ref(box, 1), _ref(box, 1)],
    "not_a_ref": lambda box: [_ref(box, 1), "INBOX:1"],
    "line_break": lambda box: [_ref(box, 1) + "\r\n"],
}


@pytest.mark.parametrize("kind", FOREIGN)
def test_mixed_foreign_and_malformed_refs_reach_no_server(
    server: Server, box: Box, kind: str
) -> None:
    """T-14."""
    _refused(server, box, FOREIGN[kind](box), "invalid_input")


def test_more_refs_than_the_cap_are_refused_before_any_is_decoded(server: Server, box: Box) -> None:
    """L-94: four refs, none of them valid."""
    assert "(L-94)" in _refused(server, box, ["?"] * 4, "limit_exceeded")


def test_the_cap_itself_passes(server: Server, box: Box) -> None:
    assert _data(_propose(server, [_ref(box, uid) for uid in (1, 2, 3)]))["count"] == 3
