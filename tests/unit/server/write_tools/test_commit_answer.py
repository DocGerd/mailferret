"""T-32: once ``engine.commit`` has answered, the tool answers with that result, never a code."""

from __future__ import annotations

import threading
import time
from typing import Any

import pytest

from mailferret.server.result import ResponseTooLargeError
from tests.support.write_boxes import Box
from tests.unit.server.write_tools.conftest import Make, Server, text_of

_DEADLINE_SECONDS = 2


def _is_the_result(result: Any, outcome: str = "done") -> None:
    assert not text_of(result).startswith("["), text_of(result)
    assert result.structured_content["outcome"] == outcome
    assert [s["status"] for s in result.structured_content["steps"]] == ["ok"]
    assert result.is_error == (outcome != "done")


def _approved(server: Server) -> str:
    return server.approved("move")


def test_a_commit_past_the_tool_deadline_is_still_awaited(make: Make) -> None:
    # The engine's clock is injected and stands still, so only the server's own time passes.
    server = make(tool_deadline_seconds=_DEADLINE_SECONDS)
    proposal_id = _approved(server)
    operation = server.operations["move"]
    apply = operation.apply
    ran: list[bool] = []

    def slow(run: Any, plan: Any) -> Any:
        outcome = apply(run, plan)
        # Past the deadline and the grace a read tool gets.
        time.sleep(_DEADLINE_SECONDS + 2.5)
        ran.append(True)
        return outcome

    operation.apply = slow
    result = server.commit(proposal_id)
    assert ran
    _is_the_result(result)


def test_a_busy_build_slot_does_not_hold_the_result_back(make: Make) -> None:
    server = make()
    proposal_id = _approved(server)
    release = threading.Event()
    held = server.holder.build_pool("work").submit(release.wait, 60)
    try:
        _is_the_result(server.commit(proposal_id))
        assert not held.done()
    finally:
        release.set()


def test_a_result_over_l19_falls_back_to_the_outcome_and_steps(make: Make) -> None:
    server = make()
    proposal_id = _approved(server)
    server.runtime.limits = server.runtime.limits.model_copy(update={"max_response_bytes": 10})
    result = server.commit(proposal_id)
    _is_the_result(result)
    assert "The full result could not be shown." in text_of(result)
    assert result.structured_content is not None
    assert set(result.structured_content) == {"proposal_id", "outcome", "steps"}


@pytest.mark.parametrize(
    ("name", "error"),
    [
        ("commit_out", ValueError("a rendering bug")),
        ("commit_out", KeyError("a rendering bug")),
        ("build_result", ResponseTooLargeError("too large")),
    ],
)
def test_a_failure_while_building_falls_back(
    make: Make, monkeypatch: pytest.MonkeyPatch, name: str, error: Exception
) -> None:
    server = make()
    proposal_id = _approved(server)
    called: list[bool] = []

    def commit_out(done: Any) -> Any:
        called.append(True)
        raise error

    def build_result(
        model: Any, limits: Any = None, *, nonce: Any = None, deadline: Any = None
    ) -> Any:
        called.append(True)
        raise error

    stubs = {"commit_out": commit_out, "build_result": build_result}
    monkeypatch.setattr(server.w.tools, name, stubs[name])
    result = server.commit(proposal_id)
    assert called
    _is_the_result(result)


def test_the_fallback_of_a_result_that_is_not_done_is_an_error(
    make: Make, box: Box, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = make()
    proposal_id = _approved(server)
    box.fail("UID MOVE", "no")

    def broken(done: Any) -> Any:
        raise ValueError("a rendering bug")

    monkeypatch.setattr(server.w.tools, "commit_out", broken)
    result = server.commit(proposal_id)
    assert result.is_error and not text_of(result).startswith("[")
    assert result.structured_content is not None
    assert result.structured_content["outcome"] == "not_done"
    assert result.structured_content["steps"][0]["status"] == "refused"
