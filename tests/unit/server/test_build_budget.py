"""A§2.2/A§3: one absolute end per call, one build slot per account."""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from mcp import Client
from mcp.types import CallToolResult

from mailferret.config import Config
from mailferret.limits import Limits
from mailferret.query import Deadline
from mailferret.server import app
from mailferret.server.app import build_server
from mailferret.server.models import ToolResult
from mailferret.server.runtime import Runtime, RuntimeHolder, build_runtime
from tests.support.imap_fake import FakeImapServer, TlsMaterial
from tests.unit.query.mailbox import FakeMailbox, Msg
from tests.unit.server.conftest import Make, account_config
from tests.unit.server.test_deadline import DEADLINE, GRACE, LIMITS, _Loop, _text
from tests.unit.server.test_reload import _runtime

TIMEOUT = "[timeout] the tool deadline passed"


class _Stuck:
    """Stands in for `build_result`: blocks for models of `account` until released."""

    def __init__(self, real: Any, account: str | None) -> None:
        self.real = real
        self.account = account
        self.release = threading.Event()
        self.started: list[str | None] = []

    def __call__(
        self, model: ToolResult, limits: Limits, *, deadline: Deadline | None = None
    ) -> CallToolResult:
        owner = getattr(model, "account", None)
        self.started.append(owner)
        if owner == self.account:
            assert self.release.wait(20)
        return self.real(model, limits, deadline=deadline)


@pytest.fixture
def loop() -> Iterator[_Loop]:
    running = _Loop()
    yield running
    running.close()


def _install(monkeypatch: pytest.MonkeyPatch, account: str | None) -> Iterator[_Stuck]:
    monkeypatch.setattr(app, "DEADLINE_GRACE_SECONDS", GRACE)
    stand_in = _Stuck(app.build_result, account)
    monkeypatch.setattr(app, "build_result", stand_in)
    try:
        yield stand_in
    finally:
        stand_in.release.set()


@pytest.fixture
def stuck_a(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Stuck]:
    yield from _install(monkeypatch, "a")


@pytest.fixture
def stuck_accounts(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Stuck]:
    """Blocks the `list_accounts` build, whose model has no account."""
    yield from _install(monkeypatch, None)


def test_a_slow_reload_and_a_slow_build_of_list_accounts_share_one_end(
    tmp_path: Path,
    fake: FakeImapServer,
    tls_material: TlsMaterial,
    stuck_accounts: _Stuck,
    loop: _Loop,
) -> None:
    spent = 0.7
    empty = _runtime(tmp_path, {}, limits=LIMITS)
    gained = _runtime(tmp_path, {"one": account_config(fake, tls_material)}, limits=LIMITS)

    def slow() -> Runtime | None:
        time.sleep(spent)
        return gained

    mcp = build_server(RuntimeHolder(empty, slow))

    async def go() -> CallToolResult:
        async with Client(mcp) as client:
            return await client.call_tool("list_accounts", {})

    try:
        start = time.monotonic()
        result = asyncio.run_coroutine_threadsafe(go(), loop.loop).result(30)
        elapsed = time.monotonic() - start
    finally:
        stuck_accounts.release.set()
        gained.close()
    assert stuck_accounts.started
    assert result.is_error and _text(result).startswith(TIMEOUT)
    assert DEADLINE + GRACE <= elapsed < DEADLINE + GRACE + 0.25, elapsed


def test_an_overrun_build_of_one_account_leaves_the_others_and_list_accounts_served(
    make: Make,
    fake: FakeImapServer,
    fake_other: FakeImapServer,
    stuck_a: _Stuck,
    loop: _Loop,
) -> None:
    FakeMailbox({1: Msg(1)}).install(fake)
    FakeMailbox({1: Msg(1)}).install(fake_other)
    harness = make({"a": fake, "b": fake_other}, config_limits=LIMITS)
    first = loop.call(harness, {"account": "a"})
    assert first.is_error and _text(first).startswith(TIMEOUT)
    assert stuck_a.started == ["a"]
    other = loop.call(harness, {"account": "b"})
    assert not other.is_error
    assert stuck_a.started == ["a", "b"]

    async def accounts() -> CallToolResult:
        async with Client(harness.mcp) as client:
            return await client.call_tool("list_accounts", {})

    assert not asyncio.run_coroutine_threadsafe(accounts(), loop.loop).result(30).is_error
    assert stuck_a.started == ["a", "b", None]


def test_a_second_call_of_the_blocked_account_times_out_without_taking_another_slot(
    make: Make, fake: FakeImapServer, stuck_a: _Stuck, loop: _Loop
) -> None:
    FakeMailbox({1: Msg(1)}).install(fake)
    harness = make({"a": fake, "b": fake}, config_limits=LIMITS)
    assert loop.call(harness, {"account": "a"}).is_error
    start = time.monotonic()
    second = loop.call(harness, {"account": "a"})
    assert second.is_error and _text(second).startswith(TIMEOUT)
    assert time.monotonic() - start < DEADLINE + GRACE + 0.5
    assert stuck_a.started == ["a"]
    stuck_a.release.set()
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        third = loop.call(harness, {"account": "a"})
        if not third.is_error:
            break
        time.sleep(0.1)
    assert not third.is_error


def test_each_key_has_its_own_single_slot_pool() -> None:
    holder = RuntimeHolder(build_runtime(Config()))
    a, b, none = holder.build_pool("a"), holder.build_pool("b"), holder.build_pool()
    assert len({id(a), id(b), id(none)}) == 3
    assert holder.build_pool("a") is a
    assert a._max_workers == 1
    holder.shutdown_builds()
