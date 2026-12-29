"""``propose_delete_folder`` through the server: arguments, preview, result (T-26, T-34)."""

from __future__ import annotations

from typing import Any

import pytest

from mailferret.cli.approve import render
from mailferret.limits import MAX_FOLDER_NAME_BYTES
from tests.support.write_boxes import Box, Message
from tests.unit.server.write_tools.conftest import TOOL, Make, Server, text_of

OP = "delete_folder"


def _server(make: Make) -> Server:
    server = make({"work": (OP,)}, stubs=True)
    assert server.operations[OP] is server.w.delete_folder.OPERATION
    return server


def _data(result: Any) -> dict[str, Any]:
    assert result.structured_content is not None, text_of(result)
    return dict(result.structured_content)


def _propose(server: Server, folder: str) -> Any:
    return server.call(TOOL[OP], {"folder": folder})


def test_propose_shows_the_folder_and_the_warning_and_commit_reports_it(
    make: Make, box: Box
) -> None:
    server = _server(make)
    result = server.propose(OP)
    assert not result.is_error, text_of(result)
    shown = _data(result)
    assert [(f["role"], f["name"]["text"]) for f in shown["folders"]] == [("delete", "Old")]
    assert (shown["count"], shown["messages"], shown["method"]) == (0, [], None)
    assert shown["write_notes"] == ["mail_delivered_during_delete_is_lost"]
    assert shown["facts"]["message_count"] == 0
    assert "lost with the folder" in shown["facts"]["warning"]["text"]
    assert box.writes() == []

    stored = server.store().read_proposal(shown["proposal_id"])
    assert stored is not None
    lines, _ = render(stored.proposal, "utf-8")
    assert 'Folder (delete): "Old"' in lines
    assert any(
        line.startswith('preview.warning: "') and "lost with the folder" in line for line in lines
    )
    assert "preview.message_count: 0" in lines

    server.decide(shown["proposal_id"])
    done = server.commit(shown["proposal_id"])
    assert not done.is_error, text_of(done)
    data = _data(done)
    assert data["outcome"] == "done"
    assert [(f["name"]["text"], f["state"]) for f in data["folders"]] == [("Old", "deleted")]
    assert "Old" not in box.folders


def test_a_folder_that_is_not_empty_is_refused_without_naming_it(make: Make, box: Box) -> None:
    box.add("Zebra")
    box.deliver("Zebra", Message())
    result = _propose(_server(make), "Zebra")
    assert result.is_error and text_of(result).startswith("[refused] ")
    assert "Zebra" not in text_of(result)
    assert box.writes() == []


@pytest.mark.parametrize(
    "folder",
    [
        "",
        "x" * (MAX_FOLDER_NAME_BYTES + 1),
        "x" * 1_000_000,
        "\u00fc" * (MAX_FOLDER_NAME_BYTES // 2 + 1),
        "Old\r\nDELETE INBOX",
        "Old\x00",
        "Old\x1b[2J",
        "Old\u2028",
    ],
)
def test_a_hostile_argument_gets_a_fixed_answer_before_any_command(
    make: Make, box: Box, folder: str
) -> None:
    result = _propose(_server(make), folder)
    assert result.is_error
    assert text_of(result).startswith("[not_found] no folder answers to that name")
    assert len(text_of(result)) < 200
    assert box.commands() == []


def test_a_lone_surrogate_gets_a_fixed_answer(make: Make, box: Box) -> None:
    server = _server(make)
    result = _propose(server, "Old\ud800")
    assert result.is_error
    assert text_of(result).startswith("[not_found] no folder answers to that name")
    assert box.commands() == []


def test_the_longest_name_is_still_looked_up(make: Make, box: Box) -> None:
    name = "x" * MAX_FOLDER_NAME_BYTES
    result = _propose(_server(make), name)
    assert text_of(result).startswith("[not_found] ")
    assert any(line.startswith("LIST") for line in box.commands())


def test_the_length_is_checked_before_the_argument_is_scanned(
    make: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = _server(make)
    scanned: list[int] = []

    class Scan:
        def search(self, text: str) -> None:
            scanned.append(len(text))

    monkeypatch.setattr(server.w.tools.delete_folder, "_UNSHOWABLE", Scan())
    _propose(server, "x" * (MAX_FOLDER_NAME_BYTES + 1))
    assert scanned == []
    _propose(server, "Old")
    assert scanned == [3]
