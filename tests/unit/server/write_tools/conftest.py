"""A server with write tools on the scripted mailbox.

``w`` loads the write modules for one test (``tests.support.write_modules``); ``serve`` refuses
to run while they are loaded, so nothing here imports them at module level. The operations are
the fakes of ``tests/unit/write``, each with a fixed request; with ``stubs=True`` the real ones,
which build their own request from the arguments below.
"""

from __future__ import annotations

import asyncio
import importlib
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from mcp import Client
from mcp.types import CallToolResult, Tool

from mailferret.approval import ApprovalStore, DecisionRecord
from mailferret.config import Account, Config
from mailferret.credentials import EntryKey, Secret
from mailferret.credentials.memory import MemoryBackend
from mailferret.limits import Limits
from mailferret.server.app import INSTRUCTIONS, build_server
from mailferret.server.refs import MessageRef, encode_ref
from mailferret.server.runtime import RuntimeHolder, build_runtime
from tests.support.imap_fake import TlsMaterial
from tests.support.write_boxes import CAPABILITIES, Box, Clock, Message, Timer
from tests.support.write_modules import write_package
from tests.unit.server.conftest import HOST, LOGIN, account_config
from tests.unit.write.fakes import move_request, operations

ALL = ("move", "trash", "create_folder", "delete_folder", "rename_folder")
TOOL = {
    "move": "propose_move_messages",
    "trash": "propose_trash_messages",
    "create_folder": "propose_create_folder",
    "delete_folder": "propose_delete_folder",
    "rename_folder": "propose_rename_folder",
}
REQUESTS: Mapping[str, Any] = {
    "move": move_request(),
    "trash": move_request(target="Trash"),
    "create_folder": ("New",),
    "delete_folder": "Old",
    "rename_folder": ("Old", "New"),
}


@pytest.fixture
def w() -> Iterator[SimpleNamespace]:
    with write_package() as modules:
        modules.tools = importlib.import_module("mailferret.server.write_tools")
        yield modules


@pytest.fixture
def box(tls_material: TlsMaterial) -> Iterator[Box]:
    """``INBOX`` with three messages, ``Archive``, ``Trash``, ``Old`` (empty)."""
    with Box(tls_material, capabilities=CAPABILITIES) as made:
        for _ in range(3):
            made.deliver("INBOX", Message())
        made.add("Archive", special=["\\Archive"])
        made.add("Trash", special=["\\Trash"])
        made.add("Old")
        yield made


def _with_request(original: Callable[..., Any], request: Any) -> Callable[..., Any]:
    def plan(session: Any, _asked: Any, policy: Any, deadline: Any) -> Any:
        return original(session, request, policy, deadline)

    return plan


def fake_operations(w: SimpleNamespace) -> dict[str, Any]:
    made = operations(w)
    made["trash"] = operations(w)["move"]
    made["trash"].name = "trash"
    for name, operation in made.items():
        operation.plan = _with_request(operation.plan, REQUESTS[name])
    return made


def arguments(box: Box, operation: str, account: str = "work") -> dict[str, Any]:
    """Valid arguments of the propose tool, matching ``REQUESTS``."""
    validity = box.folders["INBOX"].uidvalidity
    refs = [encode_ref(MessageRef(account, "INBOX", validity, uid)) for uid in (1, 2)]
    found: dict[str, dict[str, Any]] = {
        "move": {"message_refs": refs, "target_folder": "Archive"},
        "trash": {"message_refs": refs},
        "create_folder": {"path": ["New"]},
        "delete_folder": {"folder": "Old"},
        "rename_folder": {"folder": "Old", "new_name": "New"},
    }
    return found[operation]


def config_for(
    server: Any,
    tls: TlsMaterial,
    enabled: Mapping[str, Sequence[str]],
    *,
    write: Mapping[str, Mapping[str, Any]] | None = None,
    **limits: int,
) -> Config:
    """One account per key, all on ``server``; an empty list leaves writes disabled.

    ``write`` adds or replaces keys of an account's ``write`` table.
    """
    extra = write or {}
    accounts = {
        name: account_config(
            server,
            tls,
            write={"enabled": bool(wanted), "operations": list(wanted), **extra.get(name, {})},
        )
        for name, wanted in enabled.items()
    }
    return Config.model_validate({"accounts": accounts, "limits": limits})


def memory_backend(config: Config) -> Callable[..., Any]:
    backend = MemoryBackend()
    for name in config.accounts:
        backend.set(EntryKey(name, LOGIN, HOST), Secret("secret"))

    def factory(_id: str, _account: Account, _dir: Path, _limits: Limits) -> Any:
        return backend

    return factory


class Server:
    """``box`` needs only ``server`` where a test calls no tool through ``propose``."""

    def __init__(
        self,
        w: SimpleNamespace,
        box: Any,
        tls: TlsMaterial,
        data: Path,
        enabled: Mapping[str, Sequence[str]],
        operations: Mapping[str, Any],
        *,
        write: Mapping[str, Mapping[str, Any]] | None = None,
        **limits: int,
    ) -> None:
        self.w, self.box, self.data = w, box, data
        self.operations = operations
        self.clock = Clock(1000.0)
        # Near the real time: the store's sweep compares it with file times.
        self.wall = Clock(int(time.time()) + 0.5)
        self.timers: list[Timer] = []
        config = config_for(box.server, tls, enabled, write=write, **limits)
        self.runtime = build_runtime(config, data_dir=data, backend_factory=memory_backend(config))
        self.holder = RuntimeHolder(self.runtime)
        self.writes = w.tools.build(
            config,
            self.runtime,
            INSTRUCTIONS,
            operations=operations,
            clock=self.clock,
            wall=self.wall,
            timer_factory=self._timer,
        )
        self.mcp = build_server(
            self.holder, instructions=self.writes.instructions, register=[self.writes.register]
        )

    def _timer(self, interval: float, function: Callable[[], None]) -> Timer:
        timer = Timer(interval, function)
        self.timers.append(timer)
        return timer

    def close(self) -> None:
        self.writes.close()
        self.holder.shutdown_builds()
        self.runtime.close()

    def tools(self) -> list[Tool]:
        async def go() -> list[Tool]:
            async with Client(self.mcp) as client:
                return list((await client.list_tools()).tools)

        return asyncio.run(go())

    def call(self, name: str, args: Mapping[str, Any] | None = None) -> CallToolResult:
        async def go() -> CallToolResult:
            async with Client(self.mcp) as client:
                return await client.call_tool(name, dict(args or {}))

        return asyncio.run(go())

    def propose(self, operation: str, account: str | None = None) -> CallToolResult:
        extra = {} if account is None else {"account": account}
        args = arguments(self.box, operation, account or "work")
        return self.call(TOOL[operation], args | extra)

    def proposed(self, operation: str) -> str:
        result = self.propose(operation)
        assert not result.is_error, text_of(result)
        assert result.structured_content is not None
        return str(result.structured_content["proposal_id"])

    def commit(self, proposal_id: str) -> CallToolResult:
        return self.call("commit_write", {"proposal_id": proposal_id})

    def store(self) -> ApprovalStore:
        return ApprovalStore(self.data / self.w.tools.APPROVALS_DIRECTORY, clock=self.wall)

    def decide(self, proposal_id: str, decision: str = "approved") -> None:
        store = self.store()
        stored = store.read_proposal(proposal_id)
        assert stored is not None
        store.write_decision(
            DecisionRecord(
                proposal_id,
                "approved" if decision == "approved" else "declined",
                stored.sha256,
                datetime.fromtimestamp(int(self.wall()), UTC),
            )
        )

    def approved(self, operation: str) -> str:
        proposal_id = self.proposed(operation)
        self.decide(proposal_id)
        return proposal_id

    def logins(self) -> int:
        return sum(line.startswith("LOGIN") for line in self.box.commands())


def text_of(result: CallToolResult) -> str:
    return str(result.content[0].text)  # type: ignore[union-attr]


Make = Callable[..., Server]


@pytest.fixture
def make(
    w: SimpleNamespace,
    box: Box,
    tls_material: TlsMaterial,
    tmp_path: Path,
    rename_enableable: None,
) -> Iterator[Make]:
    built: list[Server] = []

    def factory(
        enabled: Mapping[str, Sequence[str]] | None = None,
        *,
        stubs: bool = False,
        write: Mapping[str, Mapping[str, Any]] | None = None,
        **limits: int,
    ) -> Server:
        server = Server(
            w,
            box,
            tls_material,
            tmp_path / "data",
            {"work": ALL} if enabled is None else enabled,
            w.engine.OPERATIONS if stubs else fake_operations(w),
            write=write,
            **limits,
        )
        built.append(server)
        return server

    yield factory
    for server in built:
        server.close()
