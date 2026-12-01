"""A§3: a tool call is bounded at L-13 plus a fixed grace; a worker past it makes the account busy
and its late result is discarded."""

from __future__ import annotations

import asyncio
import concurrent.futures
import threading
import time
from collections.abc import Iterator
from typing import Any

import pytest
from mcp import Client
from mcp.types import CallToolResult

from mailferret.server import app
from tests.support.imap_fake import FakeImapServer
from tests.unit.query.mailbox import FakeMailbox, Msg
from tests.unit.server.conftest import Harness, Make

GRACE = 0.3
DEADLINE = 1
LIMITS = {"tool_deadline_seconds": DEADLINE}


class _Worker:
    """Stands in for a query that keeps running past L-13 until released."""

    def __init__(self, real: Any) -> None:
        self.real = real
        self.entered = threading.Event()
        self.release = threading.Event()
        self.blocking = True

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        if not self.blocking:
            return self.real(*args, **kwargs)
        self.entered.set()
        assert self.release.wait(20)
        return self.real(*args, **kwargs)


@pytest.fixture
def worker(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Worker]:
    monkeypatch.setattr(app, "DEADLINE_GRACE_SECONDS", GRACE)
    stand_in = _Worker(app.list_folders)
    monkeypatch.setattr(app, "list_folders", stand_in)
    yield stand_in
    stand_in.release.set()


class _Loop:
    """One event loop for the whole test, as in the server: `asyncio.run` would wait for the
    default executor, i.e. for the very worker that overran."""

    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()

    def call(self, harness: Harness, arguments: dict[str, Any] | None = None) -> CallToolResult:
        async def go() -> CallToolResult:
            async with Client(harness.mcp) as client:
                return await client.call_tool("list_folders", arguments or {})

        return asyncio.run_coroutine_threadsafe(go(), self.loop).result(30)

    def close(self) -> None:
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(10)


@pytest.fixture
def loop(worker: _Worker) -> Iterator[_Loop]:
    running = _Loop()
    yield running
    worker.release.set()
    running.close()


def _timed(loop: _Loop, harness: Harness) -> tuple[CallToolResult, float]:
    start = time.monotonic()
    result = loop.call(harness)
    return result, time.monotonic() - start


def _text(result: CallToolResult) -> str:
    return str(result.content[0].text)  # type: ignore[union-attr]


def test_a_call_past_l13_returns_timeout_while_its_worker_still_runs(
    make: Make, fake: FakeImapServer, worker: _Worker, loop: _Loop
) -> None:
    harness = make({"one": fake}, config_limits=LIMITS)
    result, elapsed = _timed(loop, harness)
    assert worker.entered.is_set()
    assert result.is_error
    assert _text(result).startswith("[timeout] the tool deadline passed")
    assert DEADLINE + GRACE <= elapsed < DEADLINE + 3


def test_a_second_call_during_the_overrun_is_busy_and_fast(
    make: Make, fake: FakeImapServer, worker: _Worker, loop: _Loop
) -> None:
    harness = make({"one": fake}, config_limits=LIMITS)
    assert _timed(loop, harness)[0].is_error
    second, elapsed = _timed(loop, harness)
    assert second.is_error
    assert _text(second).startswith("[timeout] the account is busy")
    assert elapsed < 0.8


def test_the_account_serves_again_after_the_worker_ends(
    make: Make, fake: FakeImapServer, worker: _Worker, loop: _Loop
) -> None:
    FakeMailbox({1: Msg(1)}).install(fake)
    harness = make({"one": fake}, config_limits=LIMITS)
    assert _timed(loop, harness)[0].is_error
    worker.blocking = False
    worker.release.set()
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        result = loop.call(harness)
        if not result.is_error:
            break
        assert _text(result).startswith("[timeout]")
        time.sleep(0.1)
    assert not result.is_error


def test_another_account_is_unaffected_by_a_busy_one(
    make: Make, fake: FakeImapServer, fake_other: FakeImapServer, worker: _Worker, loop: _Loop
) -> None:
    FakeMailbox({1: Msg(1)}).install(fake_other)
    harness = make({"one": fake, "two": fake_other}, config_limits=LIMITS)
    assert loop.call(harness).is_error
    worker.blocking = False
    assert not loop.call(harness, {"account": "two"}).is_error


def test_a_timeout_raised_inside_the_worker_is_not_the_deadline(
    make: Make, fake: FakeImapServer, monkeypatch: pytest.MonkeyPatch, loop: _Loop
) -> None:
    def raises(*args: Any, **kwargs: Any) -> Any:
        raise TimeoutError

    monkeypatch.setattr(app, "list_folders", raises)
    result = loop.call(make({"one": fake}, config_limits=LIMITS))
    assert _text(result).startswith("[server_error]")


def test_time_queued_for_a_worker_thread_counts_against_l13_once(
    make: Make, fake: FakeImapServer, monkeypatch: pytest.MonkeyPatch, loop: _Loop
) -> None:
    monkeypatch.setattr(app, "DEADLINE_GRACE_SECONDS", GRACE)
    FakeMailbox({1: Msg(1)}).install(fake)
    harness = make({"one": fake}, config_limits=LIMITS)
    pool = concurrent.futures.ThreadPoolExecutor(1)
    loop.loop.call_soon_threadsafe(loop.loop.set_default_executor, pool)
    hold = threading.Event()
    started = threading.Event()

    def occupy() -> None:
        started.set()
        hold.wait(20)

    try:
        pool.submit(occupy)
        assert started.wait(10)
        threading.Timer(DEADLINE + GRACE / 3, hold.set).start()
        result = loop.call(harness)
        assert _text(result).startswith("[timeout] the tool deadline passed")
        hold.set()
        pool.shutdown(wait=True)
        assert fake.connections == 0
        assert fake.commands == []
    finally:
        hold.set()
