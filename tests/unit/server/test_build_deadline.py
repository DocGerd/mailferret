"""A§2.2: the result build runs on its own pool inside the L-13 scope; a build past it ends the
call with `timeout` and its late result goes nowhere."""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Iterator
from typing import Any

import pytest
from mcp import Client
from mcp.types import CallToolResult

from mailferret.imap import DeadlineExceeded
from mailferret.limits import Limits
from mailferret.query import Deadline
from mailferret.server import app
from mailferret.server import result as result_module
from mailferret.server import serve as serve_module
from mailferret.server.models import ToolResult
from mailferret.server.outputs import AccountInfo, AccountList
from mailferret.server.result import build_result
from mailferret.server.runtime import Runtime, RuntimeHolder
from tests.support.imap_fake import FakeImapServer
from tests.unit.query.mailbox import FakeMailbox, Msg
from tests.unit.server.conftest import Make
from tests.unit.server.test_deadline import DEADLINE, GRACE, LIMITS, _Loop, _text, _timed

TIMEOUT = "[timeout] the tool deadline passed"


class _Build:
    """Stands in for `build_result`: blocks until released, then builds as usual."""

    def __init__(self, real: Any) -> None:
        self.real = real
        self.blocking = True
        self.release = threading.Event()
        self.entered = threading.Event()
        self.started = 0
        self.threads: list[str] = []
        self.models: list[ToolResult] = []
        self.before: list[str] = []
        self.late: list[CallToolResult] = []
        self.finished = threading.Event()

    def __call__(self, model: ToolResult, *args: Any, **kwargs: Any) -> CallToolResult:
        self.started += 1
        self.threads.append(threading.current_thread().name)
        if not self.blocking:
            return self.real(model, *args, **kwargs)
        self.models.append(model)
        self.before.append(model.model_dump_json())
        self.entered.set()
        assert self.release.wait(20)
        try:
            result: CallToolResult = self.real(model, *args, **kwargs)
        finally:
            self.finished.set()
        self.late.append(result)
        return result


@pytest.fixture
def build(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Build]:
    monkeypatch.setattr(app, "DEADLINE_GRACE_SECONDS", GRACE)
    stand_in = _Build(app.build_result)
    monkeypatch.setattr(app, "build_result", stand_in)
    yield stand_in
    stand_in.release.set()


@pytest.fixture
def loop() -> Iterator[_Loop]:
    running = _Loop()
    yield running
    running.close()


def _list(loop: _Loop, harness: Any, tool: str) -> tuple[CallToolResult, float]:
    async def go() -> CallToolResult:
        async with Client(harness.mcp) as client:
            return await client.call_tool(tool, {})

    start = time.monotonic()
    result = asyncio.run_coroutine_threadsafe(go(), loop.loop).result(30)
    return result, time.monotonic() - start


def test_the_build_runs_on_the_named_build_pool(
    make: Make, fake: FakeImapServer, build: _Build, loop: _Loop
) -> None:
    FakeMailbox({1: Msg(1)}).install(fake)
    build.blocking = False
    assert not loop.call(make({"one": fake})).is_error
    assert build.threads and all(n.startswith("mailferret-build") for n in build.threads)


def test_a_build_past_l13_ends_the_call_with_timeout_and_its_late_result_is_discarded(
    make: Make, fake: FakeImapServer, build: _Build, loop: _Loop
) -> None:
    FakeMailbox({1: Msg(1)}).install(fake)
    harness = make({"one": fake}, config_limits=LIMITS)
    result, elapsed = _timed(loop, harness)
    assert build.entered.is_set()
    assert result.is_error and _text(result).startswith(TIMEOUT)
    assert DEADLINE + GRACE <= elapsed < DEADLINE + 3
    build.release.set()
    assert build.finished.wait(10)
    assert build.before == [m.model_dump_json() for m in build.models]
    # The late build stops at its deadline check: nothing is produced, the model is unchanged.
    assert build.late == []
    build.blocking = False
    assert not loop.call(harness).is_error


def test_list_accounts_is_bounded_too(
    make: Make, fake: FakeImapServer, build: _Build, loop: _Loop
) -> None:
    harness = make({"one": fake}, config_limits=LIMITS)
    result, elapsed = _list(loop, harness, "list_accounts")
    assert result.is_error and _text(result).startswith(TIMEOUT)
    assert DEADLINE + GRACE <= elapsed < DEADLINE + 3


def test_a_saturated_pool_fails_within_the_deadline_and_skips_the_cancelled_build(
    make: Make, fake: FakeImapServer, build: _Build, loop: _Loop
) -> None:
    FakeMailbox({1: Msg(1)}).install(fake)
    harness = make({"one": fake}, config_limits=LIMITS)
    assert _timed(loop, harness)[0].is_error
    assert build.started == 1
    second, elapsed = _timed(loop, harness)
    assert second.is_error and _text(second).startswith("[timeout]")
    assert elapsed < DEADLINE + 3
    build.release.set()
    assert build.finished.wait(10)
    build.blocking = False
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        third = loop.call(harness)
        if not third.is_error:
            break
        time.sleep(0.1)
    assert not third.is_error
    assert build.started == 2


def test_the_pool_is_apart_from_the_default_executor(
    make: Make, fake: FakeImapServer, build: _Build, loop: _Loop
) -> None:
    FakeMailbox({1: Msg(1)}).install(fake)
    harness = make({"one": fake}, config_limits=LIMITS)
    assert _timed(loop, harness)[0].is_error
    names = {t.name for t in threading.enumerate()}
    assert any(n.startswith("mailferret-build") for n in names)
    build.release.set()


def test_a_shut_down_pool_refuses_new_builds() -> None:
    harness_holder = RuntimeHolder(Runtime({}, frozenset(), None, Limits()))
    pool = harness_holder.build_pool()
    assert harness_holder.build_pool() is pool
    harness_holder.shutdown_builds()
    with pytest.raises(RuntimeError):
        harness_holder.build_pool()


def _big() -> AccountList:
    infos = [
        AccountInfo(id=f"a{i}", usable=True, host="h", port=1, tls="implicit", default=False)
        for i in range(50)
    ]
    return AccountList(accounts=infos)


def test_build_result_stops_at_an_expired_deadline_and_leaves_the_model_alone() -> None:
    now = [0.0]
    deadline = Deadline(10, clock=lambda: now[0])
    model = _big()
    before = model.model_dump_json()
    small = Limits(max_response_bytes=2000)
    assert build_result(model, small, deadline=deadline)
    now[0] = 11.0
    with pytest.raises(DeadlineExceeded):
        build_result(model, small, deadline=deadline)
    assert model.model_dump_json() == before


def test_build_result_checks_the_deadline_between_trim_steps() -> None:
    model = _big()
    before = model.model_dump_json()
    calls = [0]

    def clock() -> float:
        calls[0] += 1
        return 0.0 if calls[0] < 6 else 11.0

    ticking = Deadline(10, clock=clock)
    with pytest.raises(DeadlineExceeded):
        build_result(model, Limits(max_response_bytes=2000), deadline=ticking)
    assert calls[0] >= 6
    assert model.model_dump_json() == before


def test_a_build_whose_last_make_crosses_the_deadline_is_discarded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [0.0]
    deadline = Deadline(10, clock=lambda: now[0])
    real = result_module._make

    def slow(model: ToolResult, nonce: str) -> CallToolResult:
        built = real(model, nonce)
        now[0] = 11.0
        return built

    monkeypatch.setattr(result_module, "_make", slow)
    model = _big()
    assert build_result(model, Limits(), deadline=deadline)
    now[0] = 0.0
    with pytest.raises(DeadlineExceeded):
        app._built(model, Limits(), deadline)


def test_serve_shuts_the_build_pool_down_on_exit(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    held: list[RuntimeHolder] = []

    class _Mcp:
        def run(self, transport: str) -> None:
            held[0].build_pool()

    def build(holder: RuntimeHolder) -> _Mcp:
        held.append(holder)
        return _Mcp()

    config = tmp_path / "config.toml"
    config.write_text("schema_version = 1\n", encoding="utf-8")
    monkeypatch.setattr(serve_module, "configure_logging", lambda level: None)
    monkeypatch.setattr(serve_module, "build_server", build)
    serve_module.serve(config)
    with pytest.raises(RuntimeError):
        held[0].build_pool()
