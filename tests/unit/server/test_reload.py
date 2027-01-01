"""Additive reload from zero accounts only (A§2.3)."""

from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from mcp import Client

from mailferret.config import Account, Config, ConfigError
from mailferret.credentials import EntryKey, Secret
from mailferret.credentials.memory import MemoryBackend
from mailferret.limits import DEADLINE_GRACE_SECONDS, Limits
from mailferret.logging import _clear_secrets
from mailferret.query import Deadline
from mailferret.server.app import build_server
from mailferret.server.errors import (
    BAD_CONFIG,
    NO_ACCOUNTS,
    ToolFailure,
    broken_account,
    failure_from,
)
from mailferret.server.runtime import Runtime, RuntimeHolder, build_runtime
from tests.support.imap_fake import FakeImapServer, TlsMaterial
from tests.unit.server.conftest import HOST, LOGIN, account_config


def _runtime(
    tmp_path: Path, accounts: dict[str, Any], *, limits: dict[str, int] | None = None
) -> Runtime:
    config = Config.model_validate({"accounts": accounts, **({"limits": limits} if limits else {})})
    backend = MemoryBackend()
    for name in accounts:
        backend.set(EntryKey(name, LOGIN, HOST), Secret("secret"))

    def factory(_id: str, _account: Account, _dir: Path, _limits: Limits) -> Any:
        return backend

    return build_runtime(config, data_dir=tmp_path / "data", backend_factory=factory)


def _call(mcp: Any, name: str = "list_accounts") -> tuple[bool, str]:
    async def go() -> tuple[bool, str]:
        async with Client(mcp) as client:
            result = await client.call_tool(name, {})
            return bool(result.is_error), str(result.content[0].text)  # type: ignore[union-attr]

    return asyncio.run(go())


def _tool_names(mcp: Any) -> list[str]:
    async def go() -> list[str]:
        async with Client(mcp) as client:
            return [t.name for t in (await client.list_tools()).tools]

    return asyncio.run(go())


def test_the_next_call_after_an_account_appears_succeeds(
    tmp_path: Path, fake: FakeImapServer, tls_material: TlsMaterial
) -> None:
    empty = _runtime(tmp_path, {})
    gained = _runtime(tmp_path, {"one": account_config(fake, tls_material)})
    state: list[Runtime | None] = [None]
    mcp = build_server(RuntimeHolder(empty, lambda: state[0]))
    names = _tool_names(mcp)
    assert _call(mcp) == (True, f"[not_configured] {NO_ACCOUNTS}")
    state[0] = gained
    is_error, text = _call(mcp)
    assert not is_error and "one" in text
    assert _tool_names(mcp) == names
    gained.close()


def test_a_runtime_with_accounts_is_never_swapped(
    tmp_path: Path, fake: FakeImapServer, tls_material: TlsMaterial
) -> None:
    first = _runtime(tmp_path, {"one": account_config(fake, tls_material)})
    other = _runtime(tmp_path, {"two": account_config(fake, tls_material)})
    calls: list[int] = []

    def reload() -> Runtime | None:
        calls.append(1)
        return other

    holder = RuntimeHolder(first, reload)
    mcp = build_server(holder)
    assert "one" in _call(mcp)[1]
    assert holder.current is first and not calls
    first.close()


def test_a_removed_or_invalid_config_keeps_the_zero_account_runtime(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, capfd: Any
) -> None:
    caplog.set_level(logging.DEBUG)
    empty = _runtime(tmp_path, {})

    def invalid() -> Runtime | None:
        raise ConfigError("cannot read config: /secret/path/config.toml")

    holder = RuntimeHolder(empty, invalid)
    mcp = build_server(holder)
    is_error, text = _call(mcp)
    assert is_error and text == f"[not_configured] {BAD_CONFIG}"
    assert "/secret" not in text
    seen = capfd.readouterr().err + caplog.text
    assert "/secret" not in seen and "cannot read config" not in seen
    assert holder.current is empty
    holder = RuntimeHolder(empty, lambda: None)
    assert _call(build_server(holder)) == (True, f"[not_configured] {NO_ACCOUNTS}")
    assert holder.current is empty


def test_concurrent_refreshes_build_one_runtime(
    tmp_path: Path, fake: FakeImapServer, tls_material: TlsMaterial
) -> None:
    empty = _runtime(tmp_path, {})
    gained = _runtime(tmp_path, {"one": account_config(fake, tls_material)})
    built: list[int] = []
    gate = threading.Event()

    def reload() -> Runtime | None:
        built.append(1)
        gate.wait(timeout=5)
        return gained

    holder = RuntimeHolder(empty, reload)
    seen: list[Runtime] = []
    threads = [threading.Thread(target=lambda: seen.append(holder.refresh())) for _ in range(8)]
    for t in threads:
        t.start()
    gate.set()
    for t in threads:
        t.join(timeout=10)
    assert len(built) == 1
    assert seen == [gained] * 8
    gained.close()


def _serve_reload(
    tmp_path: Path, monkeypatch: Any, reloaded: str
) -> tuple[Runtime, Runtime | None, Exception | None]:
    from mailferret.server import serve as serve_module

    config = tmp_path / "config.toml"
    config.write_text("schema_version = 1\n", encoding="utf-8")
    out: dict[str, Any] = {}

    class _Mcp:
        def run(self, transport: str) -> None:
            holder = out["holder"]
            config.write_text(reloaded, encoding="utf-8")
            try:
                out["after"] = holder.refresh()
            except Exception as exc:
                out["error"] = exc

    def build(holder: RuntimeHolder) -> _Mcp:
        out["holder"] = holder
        out["start"] = holder.current
        return _Mcp()

    monkeypatch.setattr(serve_module, "configure_logging", lambda level: None)
    monkeypatch.setattr(serve_module, "build_server", build)
    serve_module.serve(config)
    return out["start"], out.get("after"), out.get("error")


_ACCOUNT = (
    '[accounts.work]\nhost = "imap.example.com"\ntls = "implicit"\nlogin = "user@example.com"\n'
)


def test_serve_reload_uses_the_limits_of_the_reloaded_file(
    tmp_path: Path, monkeypatch: Any
) -> None:
    text = "schema_version = 1\n[limits]\nmax_page_size = 5\nauth_pause_seconds = 7200\n" + _ACCOUNT
    start, after, error = _serve_reload(tmp_path, monkeypatch, text)
    assert error is None and after is not None and after is not start
    assert after.ids() == ["work"]
    assert after.limits.max_page_size == 5
    assert after.limits.auth_pause_seconds == 7200


_ENABLED = "this feature cannot be enabled in this version"
_WRITE_REFUSED = "enabled = true needs at least one operation"
_SECRET_KEY_REFUSED = "secret-named keys are not allowed in the config"  # noqa: S105


@pytest.mark.parametrize(
    ("extra", "account_extra", "reason"),
    [
        ("", "[accounts.work.write]\nenabled = true\n", _WRITE_REFUSED),
        ("[smtp]\nenabled = true\n", "", _ENABLED),
        ("", 'password = "hunter2"\n', _SECRET_KEY_REFUSED),  # pii-check: ignore
    ],
    ids=["account-write", "smtp", "secret"],
)
def test_serve_reload_of_a_file_enabling_write_or_holding_a_secret_stays_at_zero(
    tmp_path: Path,
    monkeypatch: Any,
    caplog: pytest.LogCaptureFixture,
    capfd: Any,
    extra: str,
    account_extra: str,
    reason: str,
) -> None:
    caplog.set_level(logging.DEBUG)
    text = "schema_version = 1\n" + extra + _ACCOUNT + account_extra
    _start, after, error = _serve_reload(tmp_path, monkeypatch, text)
    assert isinstance(error, ConfigError)
    assert after is None
    assert reason in str(error)
    assert "hunter2" not in str(error)
    assert failure_from(error).text == BAD_CONFIG
    seen = capfd.readouterr().err + caplog.text
    assert "hunter2" not in seen and str(tmp_path) not in seen


def test_the_build_pool_is_not_held_up_by_a_blocked_reload(tmp_path: Path) -> None:
    entered = threading.Event()
    release = threading.Event()

    def reload() -> Runtime | None:
        entered.set()
        release.wait(timeout=10)
        return None

    holder = RuntimeHolder(_runtime(tmp_path, {}), reload)
    refresher = threading.Thread(target=holder.refresh)
    refresher.start()
    try:
        assert entered.wait(timeout=5)
        done = threading.Event()

        def build() -> None:
            holder.build_pool()
            holder.shutdown_builds()
            done.set()

        worker = threading.Thread(target=build)
        worker.start()
        assert done.wait(timeout=2)
        worker.join(timeout=2)
    finally:
        release.set()
        refresher.join(timeout=10)


class _SkippableLoop:
    """An event loop in its own thread whose clock, and so every timeout on it, the test moves."""

    def __init__(self) -> None:
        self._skipped = 0.0
        self._loop = asyncio.new_event_loop()
        self._loop.time = lambda: time.monotonic() + self._skipped  # type: ignore[method-assign]
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True)
        self._thread.start()

    def skip(self, seconds: float) -> None:
        self._skipped += seconds
        self._loop.call_soon_threadsafe(lambda: None)  # wakes the loop to look at its timers

    def call(self, mcp: Any, tool: str) -> concurrent.futures.Future[tuple[bool, str]]:
        async def go() -> tuple[bool, str]:
            async with Client(mcp) as client:
                result = await client.call_tool(tool, {})
                return bool(result.is_error), str(result.content[0].text)  # type: ignore[union-attr]

        return asyncio.run_coroutine_threadsafe(go(), self._loop)

    def close(self) -> None:
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(10)


@pytest.mark.parametrize("tool", ["list_accounts", "list_folders"])
def test_a_hung_zero_account_reload_times_out_and_later_calls_do_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool: str
) -> None:
    # Below the default, so a call that ignores the configured L-13 outlives the clock skip.
    empty = _runtime(tmp_path, {}, limits={"tool_deadline_seconds": 30})
    refreshing = threading.Event()
    entered = threading.Event()
    release = threading.Event()

    def hung() -> Runtime | None:
        entered.set()
        assert release.wait(20)
        return None

    holder = RuntimeHolder(empty, hung)
    refresh = holder.refresh

    def announced() -> Runtime:
        refreshing.set()
        return refresh()

    monkeypatch.setattr(holder, "refresh", announced)
    mcp = build_server(holder)
    loop = _SkippableLoop()
    results: list[tuple[bool, str]] = []
    try:
        for _ in range(2):
            refreshing.clear()
            pending = loop.call(mcp, tool)
            # The clock moves only once the call is inside its timeout, waiting on the reload.
            assert refreshing.wait(10) and entered.wait(10)
            loop.skip(empty.limits.tool_deadline_seconds + DEADLINE_GRACE_SECONDS)
            results.append(pending.result(10))
    finally:
        release.set()
        loop.close()
    for is_error, text in results:
        assert is_error and text.startswith("[timeout]")


def test_a_slow_reload_and_the_work_after_it_share_one_budget(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fake: FakeImapServer,
    tls_material: TlsMaterial,
) -> None:
    release = threading.Event()
    ran = threading.Event()
    left: list[float] = []

    def stuck(*_a: Any, deadline: Deadline) -> Any:
        left.append(deadline.remaining())
        ran.set()
        assert release.wait(20)

    monkeypatch.setattr("mailferret.server.app.list_folders", stuck)
    # Below the default, so a call that ignores the configured L-13 fails; still large against
    # the real connect and login time on both sides of the reload.
    limits = {"tool_deadline_seconds": 60}
    empty = _runtime(tmp_path, {}, limits=limits)
    gained = _runtime(tmp_path, {"one": account_config(fake, tls_material)}, limits=limits)
    budget = gained.limits.tool_deadline_seconds
    spent = budget / 2
    loop = _SkippableLoop()

    def slow() -> Runtime | None:
        loop.skip(spent)
        return gained

    mcp = build_server(RuntimeHolder(empty, slow))
    try:
        pending = loop.call(mcp, "list_folders")
        assert ran.wait(10)
        assert 0 < left[0] <= budget - spent + 1e-3, left
        loop.skip(budget - spent + DEADLINE_GRACE_SECONDS)
        done, _ = concurrent.futures.wait([pending], timeout=10)
        assert done, "the call outlived the budget it began with"
        is_error, text = pending.result()
    finally:
        release.set()
        loop.close()
        gained.close()
    assert is_error and text.startswith("[timeout]")


@pytest.fixture
def no_secrets() -> Iterator[None]:
    """A secret another test registered would mask part of the logged text."""
    _clear_secrets()
    yield
    _clear_secrets()


def _only_broken(*ids: str) -> Runtime:
    return Runtime({}, frozenset(ids), None, Limits())


def test_a_reload_with_only_unusable_accounts_keeps_the_runtime_and_names_them(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, no_secrets: None
) -> None:
    holder = RuntimeHolder(_runtime(tmp_path, {}), lambda: _only_broken("bad"))
    previous = holder.current
    with caplog.at_level(logging.WARNING), pytest.raises(ToolFailure) as raised:
        holder.refresh()
    assert holder.current is previous
    assert raised.value.code == "not_configured" and raised.value.text == broken_account("bad")
    assert "reload_unusable count=1" in caplog.text


def test_an_account_id_the_log_refuses_still_gets_the_not_configured_answer(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, no_secrets: None
) -> None:
    holder = RuntimeHolder(_runtime(tmp_path, {}), lambda: _only_broken("work-login"))
    with caplog.at_level(logging.WARNING), pytest.raises(ToolFailure) as raised:
        holder.refresh()
    assert raised.value.code == "not_configured" and "work-login" in raised.value.text
    assert "reload_unusable count=1" in caplog.text


def test_the_call_after_an_all_unusable_reload_answers_with_the_broken_account_text(
    tmp_path: Path, fake: FakeImapServer, tls_material: TlsMaterial
) -> None:
    gained = _runtime(tmp_path, {"one": account_config(fake, tls_material)})
    state = [_only_broken("bad")]
    mcp = build_server(RuntimeHolder(_runtime(tmp_path, {}), lambda: state[0]))
    assert _call(mcp) == (True, f"[not_configured] {broken_account('bad')}")
    state[0] = gained
    is_error, text = _call(mcp)
    assert not is_error and "one" in text
    gained.close()


def test_a_reload_with_one_usable_and_one_unusable_account_swaps(
    tmp_path: Path, fake: FakeImapServer, tls_material: TlsMaterial
) -> None:
    usable = _runtime(tmp_path, {"one": account_config(fake, tls_material)})
    mixed = Runtime(usable.accounts, frozenset({"bad"}), None, usable.limits)
    holder = RuntimeHolder(_runtime(tmp_path, {}), lambda: mixed)
    assert holder.refresh() is mixed
    assert holder.current.ids() == ["bad", "one"]
    usable.close()
